"""Loop station: layers, transport, tempo, calibration, saved loops. Mixed into Core, no window here."""
import json, os, shutil, threading, time, wave
from gi.repository import GLib
import numpy as np
from engine import EMPTY, READY, REC, SR
from video import clip
from util import post
MUSIC = os.environ.get("LOOPER_MUSIC", os.path.join(GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_MUSIC) or
                                                    os.path.expanduser("~/Music"), "Guitar Looper"))
CLIPS = os.path.join(GLib.get_user_cache_dir(), os.environ.get("LOOPER_NODE", "camera"), "loop videos")   # each layer's video, until saved
IDLE = 3                                                        # s without a layer being recorded before the loops' video file is closed
AUTO = os.path.join(GLib.get_user_cache_dir(), os.environ.get("LOOPER_NODE", "camera"), "unsaved loops")  # kept against a crash
GUESS = {"bluetooth": 300, "wired": 25, "speaker": 30}         # ms, until calibrated
COLORS, BINS = 8, 110


class LoopMixin:
    def loop_init(self):
        self.layers, self.trash, self.info = [], {}, {}         # slots in order; toast id -> (slots, order, playing); per slot
        self.change, self._dirty = 0, False
        self.beatlen, self.calib, self.tid = 0, None, 0
        self.small, self.change, self.kept, self.changed_t, self.autolock = set(), 0, 0, 0, threading.Lock()
        self.recovered = None
        # the video being filmed for the layers; cuts running; saved folder -> {layer id: n}. A layer is known by its id, never
        # by its slot: the engine gives a freed slot to the next layer while the last one's video may still be cut.
        self.lv, self.cutting, self.saved_as, self.uid = None, 0, {}, 0
        shutil.rmtree(CLIPS, ignore_errors=True)
        if os.path.exists(os.path.join(AUTO, "loops.json")):         # the service did not stop cleanly: those loops join the saved ones
            name = time.strftime("%Y-%m-%d %H-%M-%S", time.localtime(os.path.getmtime(os.path.join(AUTO, "loops.json")))) + " recovered"
            try:
                os.makedirs(MUSIC, exist_ok=True); shutil.move(AUTO, os.path.join(MUSIC, name)); self.recovered = name
            except OSError as e:
                print("unsaved loops not recovered:", e, flush=True)

    def loop_tick(self):
        """Every 250 ms: finished layers give back their spare memory, and a copy of unsaved loops is kept against a crash."""
        e = self.e
        for s in self.layers:
            if s not in self.small and e.state(s) == READY:
                self.layer_filmed(s)
                self.small.add(s); e.shrink(s)
        for x in (self.lv, self.filming):                      # where each layer filmed starts, read near that moment (no drift)
            for s in (x or {}).get("uids", {}).values() if x else ():
                if s in self.info and self.info[s].get("t") is None and e.state(s) == REC:
                    self.info[s]["t"] = e.frame_ns(e.rs(s))
        lv = self.lv
        if lv and self.st.rec_error():
            self.toast("The camera stopped filming the loops (" + self.st.rec_error() + ")."); self.close_lv()
        elif lv and e.recording() >= 0:
            lv["idle"] = time.monotonic()
        elif lv and time.monotonic() - lv["idle"] > IDLE:              # the late pictures of the last layer are in
            self.close_lv()
        if self.change != self.kept and e.recording() < 0 and time.monotonic() - self.changed_t > 1:
            self.kept = self.change
            if self.dirty and any(e.state(s) == READY for s in self.layers):
                self.write_loops(AUTO, background=True)
            else:
                threading.Thread(target=self.forget_unsaved, daemon=True).start()

    def forget_unsaved(self):
        with self.autolock:
            shutil.rmtree(AUTO, ignore_errors=True)

    @property
    def dirty(self):
        return self._dirty

    @dirty.setter
    def dirty(self, v):
        self._dirty = v
        self.change += 1; self.changed_t = time.monotonic()

    # ---- what the page shows
    def loop_state(self):
        e = self.e
        rec, armed, closing = e.recording() >= 0, e.armed(), e.closing()
        first = len(self.layers) <= 1
        if rec and armed:
            t = "Cancel with Backspace" if first else f"Starts with the loop, {self.nbars()}" if closing else "Waiting for the loop to start"
            m, css = ("Get ready" if first else "Waiting…"), "wait"
        elif rec:
            t = "Stops by itself at the end of the loop" if closing and not self.beatlen else f"Stops by itself after {self.nbars()}" if closing else \
                "Press Space at the end of your pattern" if first else "Press Space: stops at the end of the loop"
            m, css = ("Recording" if closing else "Stop recording"), "rec"
        else:
            t = "Sing or play along, nothing is added" if e.playing() and self.layers else "Stopped" if self.layers else "Ready"
            m, css = ("Add a layer" if self.layers else "Record a loop"), ""
        return dict(hint=t, main=m, css=css, rec=rec, armed=bool(armed), playing=bool(e.playing()), base=e.base(), beatlen=self.beatlen,
                    layers=[self.layer_state(i, s) for i, s in enumerate(self.layers, 1)])

    def layer_state(self, i, s):
        v, st, n = self.info[s], self.e.state(s), self.e.len(s)
        bars = round(self.bars_of(n))
        name = (f"{bars} bar{'s' * (bars != 1)}" if self.beatlen else f"{n / SR:.1f} s") if st == READY else "Waiting…" if self.e.armed() else "Recording"
        return dict(id=s, n=i, name=name, ready=st == READY, vol=v["vol"], mute=v["mute"], col=v["col"], off=self.e.off(s), len=n, env=self.envelope(s, st))

    def envelope(self, s, st):
        p = self.info[s]
        if p["env"] is not None and st == READY:
            return p["env"]
        n = self.e.len(s) if st == READY else min(self.e.written(s), SR * 240)
        if n < 2000:
            return []
        step = max(1, n // BINS)
        a = self.e.audio(s, n); k = min(BINS, len(a) // step)
        env = np.abs(a[:k * step].reshape(k, step)[:, ::max(1, step // 64)]).max(1)
        env = [round(float(x), 2) for x in env / max(.05, float(env.max()))]
        if st == READY:
            p["env"] = env
        return env

    # ---- tempo and delay
    def metro(self):
        if self.c["mode"] != "tempo":
            return self.toast("The metronome works in Tempo mode.")
        self.set("metronome", not self.c["metronome"])

    def pair(self):
        return f"{self.mic}|{self.out}|{self.kind()}"

    def kind(self):
        return next((o[2] for o in self.outs if o[0] == self.out), "wired")

    def lat(self):
        return self.c["lat"].get(self.pair(), GUESS[self.kind()])

    def set_lat(self, v):
        self.c["lat"][self.pair()] = min(900.0, max(0.0, float(v))); self.apply()

    # ---- actions
    def press(self):
        e = self.e
        if self.calib:
            return
        if e.recording() >= 0:
            e.rec(0, 0); return
        first = not self.layers
        if first:
            self.flush_trash()
            if e.base():
                e.reset(); time.sleep(.02)
        fixed = cnt = 0
        if self.c["mode"] == "tempo" and first:
            self.beatlen = round(SR * 60 / self.c["bpm"])       # whole frames: 1, 2 or 4 bars always line up
            fixed = self.beatlen * self.c["beats"] * self.c["bars"]
            cnt = round(self.beatlen * self.c["beats"]) if self.c["countin"] else 0
            e.reset(); self.apply()
        elif first:
            self.beatlen = 0
        elif self.beatlen:
            fixed = round(self.beatlen * self.c["beats"] * self.c["bars"])
        s = e.rec(fixed, cnt)
        if s < 0:
            return self.toast("No room for another layer. Delete one first.")
        self.add(s); self.dirty = True
        self.film_layer(s)

    def add(self, s):
        used = {self.info[x]["col"] for x in self.layers if x in self.info}
        self.layers.append(s)
        self.info[s] = dict(vol=1.0, mute=False, env=None, col=min(set(range(COLORS)) - used or {s % COLORS}), clip=None, uid=self.next_uid(), t=None)

    def next_uid(self):
        self.uid += 1
        return self.uid

    def cancel(self):
        s = self.e.recording()
        if s >= 0:
            self.e.cancel(); time.sleep(.02)
            if s in self.layers:
                self.layers.remove(s)
            self.drop_clip(s); self.info.pop(s, None); self.small.discard(s); self.e.free(s)

    def toggle_play(self):
        if self.e.playing():
            self.cancel(); self.e.stop()
        elif self.layers:
            self.e.play()

    def undo(self):
        """Cancel the take being recorded, else remove the last layer."""
        if self.e.recording() >= 0:
            return self.cancel()
        if self.layers:
            self.remove([self.layers[-1]])

    def clear(self):
        self.cancel()
        if self.layers:
            self.remove(list(self.layers))

    def delete(self, s):
        if s in self.layers:
            self.remove([s])

    def remove(self, slots):
        if self.e.recording() in slots:
            return self.cancel()
        order, was = list(self.layers), self.e.playing()
        for s in slots:
            self.e.set_on(s, 0); self.layers.remove(s)
        if not self.layers:
            self.e.stop()
        self.dirty = True
        self.tid += 1; k = self.tid
        self.trash[k] = (slots, order, was, self.beatlen, {x: self.c[x] for x in ("mode", "bpm", "beats")})
        self.toast(f"{len(slots)} layers removed" if len(slots) > 1 else "Layer removed", "Restore", ["restore", k])
        GLib.timeout_add(9000, lambda: self.purge(k))

    def restore(self, k):
        if k not in self.trash:
            return
        slots, order, was, beatlen, tempo = self.trash.pop(k)
        if not self.layers:                                     # the tempo these loops were played at
            self.beatlen = beatlen; self.c.update(tempo); self.apply()
        for s in slots:
            self.e.set_on(s, 1)
        self.dirty = True
        now = self.layers
        self.layers = [s for s in order if s in now or s in slots] + [s for s in now if s not in order]
        if was:
            self.e.play()

    def purge(self, k):
        if k in self.trash:
            for s in self.trash.pop(k)[0]:
                self.e.free(s); self.drop_clip(s); self.info.pop(s, None); self.small.discard(s)

    def flush_trash(self):
        for k in list(self.trash):
            self.purge(k)

    def mute(self, s):
        if s in self.layers:
            v = self.info[s]; v["mute"] = not v["mute"]; self.e.set_mute(s, int(v["mute"]))

    def mute_n(self, n):
        if 0 < n <= len(self.layers):
            self.mute(self.layers[n - 1])

    def vol(self, s, x):
        if s in self.layers:
            self.info[s]["vol"] = x = min(1.5, max(0.0, float(x))); self.e.set_vol(s, x)

    def bars_of(self, n):
        return n / (self.beatlen * self.c["beats"]) if self.beatlen else 0

    def nbars(self):
        s = self.e.recording()
        n = round(self.bars_of(self.e.len(s))) if s >= 0 else 0
        return f"{n} bar{'s' * (n != 1)}"

    # ---- calibration
    def calibrate(self):
        if self.calib or not self.out or self.filming:
            return
        self.cancel()
        self.calib = True
        pair = self.pair()
        self.wake.set()
        t0, started = time.monotonic(), []
        def poll():
            late = time.monotonic() - t0
            if not started:                                     # the headphones may just be getting connected
                if self.links[1] or late > 4:
                    started.append(1); self.e.cal()
            elif self.e.cal_state() == 2 and late > 1.5:
                self.calib = None
                lag, spread, n = self.e.cal_result()
                print(f"calibration {pair}: lag {lag} frames, spread {spread} ms, {n} chirps heard", flush=True)
                if lag and n >= 6 and spread < 4:
                    self.c["lat"][pair] = round(lag / SR * 1000, 2); self.apply()
                    self.toast(f"Delay measured: {lag / SR * 1000:.0f} ms ({n} chirps out of 8, within {spread:.1f} ms)")
                else:
                    self.toast("Not measured: the chirps were not heard clearly. Put the headphones down near the microphone without holding them, keep quiet, then try again.")
            elif late > 18:
                self.calib = None
                self.toast("Not measured: no sound from the audio system. Check the microphone and the headphones.")
            return bool(self.calib)
        GLib.timeout_add(100, poll)

    # ---- saved loops
    def saved(self):
        try:
            return sorted((d for d in os.listdir(MUSIC) if os.path.exists(os.path.join(MUSIC, d, "loops.json"))), reverse=True)
        except OSError:
            return []

    def save(self):
        if not any(self.e.state(s) == READY for s in self.layers):
            return self.toast("Nothing to save yet.")
        d = os.path.join(MUSIC, time.strftime("%Y-%m-%d %H-%M-%S"))
        n = self.write_loops(d)
        self.dirty = False
        v = sum(1 for x in self.layers if self.e.state(x) == READY and self.info[x].get("clip"))
        pend = self.lv or self.cutting or (self.filming or {}).get("uids")
        self.toast(f"Saved {n} layer{'s' * (n > 1)}" + (f", {v} with {'its' if n == 1 else 'their'} video" if v else "") +
                   (", the videos still being cut join them" if pend else "") + " and the mix", "Show", ["show_loops", os.path.basename(d)])

    def write_loops(self, d, mix=True, background=False):
        """Each layer as a WAV, loops.json, and the mix of one turn. The sound is copied here, written now or in a thread."""
        ready = [s for s in self.layers if self.e.state(s) == READY]
        if not ready:
            return 0
        meta = dict(base=self.e.base(), beatlen=self.beatlen, beats=self.c["beats"], bars=self.c["bars"], bpm=self.c["bpm"], mode=self.c["mode"], layers=[])
        files = []
        clips = []
        for i, s in enumerate(ready, 1):
            p = self.info[s]
            files.append((f"layer {i}.wav", self.e.audio(s).copy(), self.e.off(s), p["vol"], p["mute"]))
            if p.get("clip"):
                clips.append((p["clip"], f"layer {i}.mov"))
            meta["layers"].append(dict(file=f"layer {i}.wav", off=self.e.off(s), vol=p["vol"], mute=p["mute"]))
        self.saved_as = {k: v for k, v in list(self.saved_as.items())[-8:]}
        self.saved_as[d] = {self.info[s]["uid"]: i for i, s in enumerate(ready, 1)}   # a video still being cut joins this folder when ready
        loopvol = self.c["loopvol"]
        def work():
            with self.autolock:
                tmp = d + ".part"
                shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
                for name, a, *_ in files:
                    write_wav(os.path.join(tmp, name), a)
                for src, name in clips:
                    try:
                        os.link(src, os.path.join(tmp, name))
                    except OSError:
                        shutil.copyfile(src, os.path.join(tmp, name))
                if mix:
                    total = max(len(a) for _, a, *_ in files)
                    m = np.zeros(total, np.float32)
                    for _, a, off, vol, mute in files:
                        if not mute:
                            m += a[(np.arange(total) - off) % len(a)] * vol * loopvol
                    write_wav(os.path.join(tmp, "mix.wav"), m / max(1, float(np.abs(m).max()) / .97))
                with open(os.path.join(tmp, "loops.json"), "w") as f:
                    json.dump(meta, f, indent=1)
                shutil.rmtree(d, ignore_errors=True); os.replace(tmp, d)
        if background:
            threading.Thread(target=lambda: _quiet(work), daemon=True).start()
        else:
            os.makedirs(os.path.dirname(d), exist_ok=True); work()
        return len(ready)

    # ---- each layer's video
    def film_layer(self, s):
        """The camera films while a layer is recorded; the layer gets the part filmed during it, cut once the file is closed."""
        f = self.filming
        if not self.c["loopfilm"] or not self.c["cam"] or self.measuring:
            return
        if f and not f["video"]:
            return self.toast("This take has no picture: this layer has no video.")
        if not f and (not self.st.live(0) or not self.st.mix):
            return self.toast("No picture from the camera: this layer has no video.")
        x = f
        if not f:                                               # else the take is being filmed: the layer is cut from it
            if not self.lv:
                os.makedirs(CLIPS, exist_ok=True)
                path = os.path.join(CLIPS, f"film {time.strftime('%H-%M-%S')} {self.info[s]['uid']}.mkv")
                try:
                    self.st.record(path)
                except Exception as e:
                    return self.toast("The camera cannot film the loops: " + str(e))
                self.lv = dict(path=path, idle=time.monotonic())
            x = self.lv
        x.setdefault("uids", {})[self.info[s]["uid"]] = s

    def layer_filmed(self, s):
        """A layer filmed while it was recorded is finished: where its sound starts, on the system clock, and the sound."""
        p = self.info[s]
        for x in (self.lv, self.filming):
            if x and p["uid"] in x.get("uids", {}):
                x.setdefault("jobs", {})[p["uid"]] = (p["t"] or self.e.frame_ns(self.e.rs(s)), self.e.audio(s, self.e.len(s)).copy())

    def unfilmed(self, x, why):
        """Layers of this file still being recorded when it closes: said, not silently left without a video."""
        n = [u for u, s in x.get("uids", {}).items() if u not in x.get("jobs", {}) and s in self.info and self.info[s]["uid"] == u and self.e.state(s) == REC]
        if n:
            self.toast(why)

    def close_lv(self, now=False):
        """Closes the loops' video file and cuts each finished layer from it: in a thread, or now (the service stops)."""
        lv, self.lv = self.lv, None
        if not lv:
            return
        wait = self.st.detach()
        def work():
            try:
                return cut_layers(lv["path"], wait(), lv.get("jobs", {}))
            finally:
                if os.path.exists(lv["path"]):
                    os.remove(lv["path"])
        self.cutting += 1
        if now:
            return self.clips_ready(*work())
        threading.Thread(target=lambda: post(self.clips_ready, *work()), daemon=True).start()

    def take_film(self, f):
        """A take starts while the loops are filmed: it goes on in the same file, so a layer being recorded keeps its video."""
        lv, self.lv = self.lv, None
        f["video"], f["uids"], f["jobs"] = lv["path"], lv.get("uids", {}), lv.get("jobs", {})

    def clips_ready(self, done, failed=0):
        self.cutting -= 1
        if failed:
            self.toast(f"{failed} loop video{'s' * (failed > 1)} could not be made.")
        for u, out in done.items():
            s = next((s for s, p in self.info.items() if p["uid"] == u), None)
            if s is None:                                       # the layer is gone meanwhile
                os.remove(out); continue
            self.info[s]["clip"] = out
            for d, m in self.saved_as.items():                  # saved before its video was ready
                if u in m and os.path.isdir(d) and not os.path.exists(os.path.join(d, f"layer {m[u]}.mov")):
                    try:
                        shutil.copyfile(out, os.path.join(d, f"layer {m[u]}.mov"))
                    except OSError:
                        pass

    def drop_clip(self, s):
        p = (self.info.get(s) or {}).get("clip")
        if p and p.startswith(CLIPS) and os.path.exists(p):
            os.remove(p)

    def load(self, name):
        if name not in self.saved():
            return self.toast("These loops are gone.")
        d = os.path.join(MUSIC, name)
        try:
            meta = json.load(open(os.path.join(d, "loops.json")))
            data = [(read_wav(os.path.join(d, os.path.basename(x["file"]))), x) for x in meta["layers"]]
            base = int(meta["base"])
            if base <= 0 or not data or not all(len(a) for a, _ in data) or (not meta["beatlen"] and any(len(a) % base for a, _ in data)):
                raise ValueError("wrong lengths")
            mode, beats, bars, bpm = meta["mode"], int(meta["beats"]), int(meta["bars"]), int(meta["bpm"])
        except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError):
            return self.toast("These loops cannot be read.")
        self.cancel(); self.e.stop(); time.sleep(.03)
        self.flush_trash()
        self.close_lv()
        for s in self.layers:
            self.e.free(s); self.drop_clip(s)
        self.layers, self.info, self.small = [], {}, set()
        self.e.reset(); time.sleep(.03)
        self.beatlen = meta["beatlen"]
        self.c.update(beats=beats, bars=bars, bpm=bpm, mode="tempo" if mode == "tempo" else "free")
        for a, x in data:
            s = self.e.load_array(a, int(x["off"]), base)
            if s < 0:
                break
            self.add(s)
            v = os.path.join(d, os.path.splitext(os.path.basename(x["file"]))[0] + ".mov")
            self.info[s]["clip"] = v if os.path.exists(v) else None
            self.info[s].update(vol=x["vol"], mute=x["mute"]); self.e.set_vol(s, x["vol"]); self.e.set_mute(s, int(x["mute"]))
        self.apply(); self.dirty = False; self.recovered = None
        self.e.play()


def cut_layers(video, first, jobs):
    """({layer id: its video}, how many failed) for the layers filmed in this file."""
    done, failed = {}, 0
    for u, (start, audio) in jobs.items():
        out = os.path.join(CLIPS, f"layer {u} {time.monotonic_ns()}.mov")
        try:
            if not (first and start):
                raise ValueError("no picture or no time")
            clip(video, first, start, audio, out); done[u] = out
        except Exception as x:
            failed += 1; print("loop video not cut:", x, flush=True)
    return done, failed


def _quiet(f):
    try:
        f()
    except Exception as e:
        print("unsaved loops not kept:", e, flush=True)


def write_wav(path, a):
    i = (np.clip(a, -1, 1) * 8388607).astype("<i4")
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(3); w.setframerate(SR)
        w.writeframes(i.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())


def read_wav(path):
    with wave.open(path) as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 3, SR):
            raise ValueError("format")
        b = np.frombuffer(w.readframes(w.getnframes()), np.uint8).reshape(-1, 3)
    o = np.zeros((len(b), 4), np.uint8); o[:, 1:] = b
    return (o.reshape(-1).view("<i4") / 2147483648).astype(np.float32)

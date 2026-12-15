"""Generic MIDI controller driver: dispatches through a `MidiMapping` rather than a
hardcoded per-device layout, so any class-compliant MIDI DJ controller can be driven
once its mapping is known (built-in default or user-taught via MIDI Learn)."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import mido

from .actions import Action, ControllerEvent
from .calibration import calibrated_value, shape_relative
from .errorlog import RateLimitedLog
from .led_state import MAX_PADS, DeckLedState
from .midi_mapping import ACTION_CC_MODE, CC_MODE_BIPOLAR, CC_MODE_RELATIVE64, CC_MODE_TRIGGER, MidiMapping, parse_target

_ENUMERATE_LOCK = threading.Lock()
logger = logging.getLogger(__name__)
# why MIDI ports cannot be listed at all (no MIDI backend, e.g. python-rtmidi missing on a
# Python it has no build for), None while listing works: shown in Settings > Controllers
_backend_problem: str | None = None
# True when that is because the MIDI library itself could not be imported (python-rtmidi not
# installed, or no build for this Python); False for any other error (e.g. CoreMIDI failing)
_backend_missing = False


def backend_problem() -> str | None:
    """Why the last MIDI port listing failed (MIDI cannot be used at all), None when it
    worked or has not run yet."""
    return _backend_problem


def backend_missing() -> bool:
    """True when the last failed listing was the MIDI library failing to import."""
    return _backend_problem is not None and _backend_missing
LED_RESEND_SEC = 2.0   # re-send an unchanged LED this often (device may have reset it)


def _relative_steps(action: Action, v: int) -> int:
    """Signed ticks from a relative CC. Browse encoders use either two's complement
    (1 = +1, 127 = -1, e.g. DDJ-400) or offset-64 (65 = +1, 63 = -1); jogs offset-64."""
    if action in (Action.BROWSE, Action.LOOP_SIZE, Action.MOVE):
        return v if v < 32 else (v - 128 if v > 96 else v - 64)
    return v - 64


@dataclass
class GenericMidiDriver:
    controller_id: str
    port_name: str
    mapping: MidiMapping
    on_event: callable  # (ControllerEvent) -> None
    on_learned: callable = None  # (target: str) -> None, called after a MIDI Learn capture

    def __post_init__(self):
        self._port: mido.ports.BaseInput | None = None
        self._out_port: mido.ports.BaseOutput | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._learning_target: str | None = None
        # Controller Setup: last raw value (note velocity / CC value) and message count
        # per bound target, for LIVE INPUT, captures, press tests and jog tick counting.
        self.live: dict[str, int] = {}
        self.hits: dict[str, int] = {}
        self.reports_received = 0
        self.read_error: str | None = None
        self._errors = RateLimitedLog()
        # (channel, note) -> (last LED velocity sent, when): only changes (plus a slow
        # refresh in case the device lost its LED state) go out; reset on open
        self._led_sent: dict[tuple, tuple[int, float]] = {}
        self._pad_mode_shown: dict[int, str | None] = {}   # deck_slot -> pad mode the pad LEDs show
        # 14-bit controls: MSB held until its LSB arrives (only once an LSB has been seen
        # for that control - a controller that never sends one keeps working at 7 bits)
        self._cc14_msb_keys = set(self.mapping.cc_lsb.values())
        self._cc14_pending: dict[tuple[int, int], int] = {}
        self._cc14_seen: set[tuple[int, int]] = set()

    @property
    def failed(self) -> bool:
        """The input thread died (device unplugged / read error); the manager recreates
        the driver on its next scan."""
        return self.read_error is not None

    # ---- Controller Setup helpers (same shape as GenericHidDriver's) ----------------
    def live_raw(self, target: str) -> int | None:
        return self.live.get(target)

    def raw_range(self, target: str) -> tuple[int, int] | None:
        return (0, 127) if self.mapping.binding_for_target(target) else None

    def swept_range(self, target: str) -> tuple[int, int] | None:
        return (0, 127) if self.mapping.binding_for_target(target) in self.mapping.cc_map else None

    def set_calibration(self, target: str, calibration: dict | None):
        if calibration is None:
            self.mapping.calibrations.pop(target, None)
        else:
            self.mapping.calibrations[target] = calibration
        if self.on_learned:
            self.on_learned(target)

    def _record(self, target: str, value: int, count: bool = True):
        self.live[target] = value
        if count:
            self.hits[target] = self.hits.get(target, 0) + 1

    @staticmethod
    def list_ports() -> list[str]:
        # Input-port listings never overlap (this is the app's only enumeration call):
        # python-rtmidi's CoreMIDI backend (macOS) reported a port's name as None while
        # several controller managers were polling at once, and a None name broke the
        # device list. Nameless ports are dropped either way.
        global _backend_problem, _backend_missing
        with _ENUMERATE_LOCK:
            try:
                names = mido.get_input_names()
            except Exception as exc:  # noqa: BLE001 - no MIDI backend available in this environment
                problem = f"{type(exc).__name__}: {exc}"
                if problem != _backend_problem:
                    logger.warning("MIDI controllers unavailable: %s", problem)   # once, not every scan
                _backend_problem = problem
                _backend_missing = isinstance(exc, ImportError)
                return []
            _backend_problem = None
        return [n for n in names if isinstance(n, str) and n]


    # ---- MIDI Learn -----------------------------------------------------
    def start_learning(self, target: str):
        self._learning_target = target

    def cancel_learning(self):
        self._learning_target = None

    @property
    def is_learning(self) -> bool:
        return self._learning_target is not None

    def clear_binding(self, target: str):
        self.mapping.remove_binding(target)
        if self.on_learned:
            self.on_learned(target)  # persists the mapping (see ControllerManager)

    # ---- lifecycle -----------------------------------------------------
    def start(self):
        self._port = mido.open_input(self.port_name)
        self._led_sent.clear()
        self._pad_mode_shown.clear()
        self._cc14_msb_keys = set(self.mapping.cc_lsb.values())
        self._cc14_pending.clear()
        self._cc14_seen.clear()
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"midi-{self.controller_id}")
        self._thread.start()
        try:
            # Most class-compliant gear exposes the same port name for input and
            # output; LED feedback is best-effort and must never block/crash input
            # handling if the output side fails to open.
            self._out_port = mido.open_output(self.port_name)
        except Exception:  # noqa: BLE001
            self._out_port = None
        self._send_init()

    def stop(self):
        self._running = False
        if self._port:
            self._port.close()
        if self._out_port:
            self._out_port.close()
        if self._thread:
            self._thread.join(timeout=1.0)

    def _run(self):
        try:
            for msg in self._port:
                if not self._running:
                    break
                try:
                    self._dispatch(msg)
                except Exception as exc:  # noqa: BLE001 - one bad message must not kill the thread
                    self._errors.error("MIDI message handling", exc)
        except Exception as exc:  # noqa: BLE001 - port gone (unplugged); manager re-detects
            if self._running:
                self.read_error = str(exc)

    def _dispatch(self, msg: mido.Message):
        self.reports_received += 1
        if msg.type in ("note_on", "note_off"):
            self._dispatch_note(msg)
        elif msg.type == "control_change":
            self._dispatch_cc(msg)

    def _dispatch_note(self, msg: mido.Message):
        key = (msg.channel, msg.note)
        pressed = msg.type == "note_on" and msg.velocity > 0

        if self._learning_target and pressed:
            self.mapping.set_note_binding(msg.channel, msg.note, self._learning_target)
            target = self._learning_target
            self._learning_target = None
            if self.on_learned:
                self.on_learned(target)
            return

        target = self.mapping.note_map.get(key)
        if target is None:
            return
        self._record(target, 1 if pressed else 0, count=pressed)
        slot, action, payload = parse_target(target)
        mode_name = self.mapping.pad_note_modes.get(key)
        if pressed and mode_name and action is Action.PAD_PRESS:
            # these pads send another note range per pad mode: follow the controller's
            # mode (it may have been switched before the app started)
            self.on_event(ControllerEvent(slot, Action[mode_name]))
        if action in (Action.JOG_TOUCH, Action.SHIFT):
            self.on_event(ControllerEvent(slot, action, value=1.0 if pressed else 0.0))
        elif pressed:
            self.on_event(ControllerEvent(slot, action, value=payload))
        elif action is Action.CUE:
            self.on_event(ControllerEvent(slot, action, value=-1.0))   # CUE released
        elif action is Action.PAD_PRESS:
            self.on_event(ControllerEvent(slot, action, value=-(payload + 1)))   # pad released

    def _dispatch_cc(self, msg: mido.Message):
        key = (msg.channel, msg.control)

        if self._learning_target:
            if key in self.mapping.cc_lsb:
                return   # the fine half of a 14-bit control: learn its MSB (sent first) instead
            self.mapping.set_cc_binding(msg.channel, msg.control, self._learning_target)
            target = self._learning_target
            self._learning_target = None
            if self.on_learned:
                self.on_learned(target)
            return

        msb_key = self.mapping.cc_lsb.get(key)
        if msb_key is not None:
            # LSB of a 14-bit control: completes the MSB that came just before it
            msb = self._cc14_pending.pop(msb_key, None)
            self._cc14_seen.add(msb_key)
            target = self.mapping.cc_map.get(msb_key)
            if msb is None or target is None:
                return
            self._apply_absolute_cc(target, msb, msb * 128 + msg.value, 16383)
            return

        target = self.mapping.cc_map.get(key)
        if target is None:
            return
        slot, action, payload = parse_target(target)
        mode = ACTION_CC_MODE.get(action, "unipolar")
        if mode == CC_MODE_RELATIVE64:
            # jog: accumulate the signed tick count instead of the last value
            self._record(target, self.live.get(target, 0) + _relative_steps(action, msg.value))
        elif mode == CC_MODE_TRIGGER:
            self._record(target, msg.value, count=msg.value > 0)
        cal = self.mapping.calibrations.get(target)

        if mode == CC_MODE_TRIGGER:
            if msg.value > 0:
                self.on_event(ControllerEvent(slot, action, value=payload))
            return
        if mode == CC_MODE_RELATIVE64:
            if action in (Action.BROWSE, Action.LOOP_SIZE, Action.MOVE):
                # Browse encoders use one of two relative encodings: two's complement
                # (1 = +1, 127 = -1, e.g. DDJ-400 / DDJ-FLX4) or offset-64 (65 = +1, 63 = -1).
                steps = _relative_steps(action, msg.value)
                if cal and cal.get("reversed"):
                    steps = -steps
                self.on_event(ControllerEvent(slot, action, value=float(steps)))
            else:
                self.on_event(ControllerEvent(slot, action, value=shape_relative(cal, (msg.value - 64) / 64.0)))
            return
        if key in self._cc14_msb_keys and key in self._cc14_seen:
            # MSB of a 14-bit control whose LSB is known to follow: apply both together
            # (applying the coarse MSB first made the value step back by up to 1/128)
            self._cc14_pending[key] = msg.value
            return
        self._apply_absolute_cc(target, msg.value, msg.value, 127)

    def _apply_absolute_cc(self, target: str, raw7: int, raw: int, full: int):
        """A fader / knob position: `raw7` the 7-bit (MSB) value, `raw` the position at
        full resolution, 0..`full` (127 for a 7-bit control, 16383 for a 14-bit pair)."""
        slot, action, _payload = parse_target(target)
        self._record(target, raw7)
        mode = ACTION_CC_MODE.get(action, "unipolar")
        cal = self.mapping.calibrations.get(target)
        if cal and "raw_min" in cal:
            # calibrations are captured on the 0..127 scale (fractional for 14-bit)
            self.on_event(ControllerEvent(slot, action, value=calibrated_value(cal, raw * 128.0 / (full + 1), action)))
            return
        if mode == CC_MODE_BIPOLAR:
            # the centre detent (7-bit 64, 14-bit 8192) must map to exactly 0 (v/127*2-1 gave +0.0079)
            centre = (full + 1) // 2
            value = (raw - centre) / centre if raw < centre else (raw - centre) / (full - centre)
        else:  # unipolar
            value = raw / full
        self.on_event(ControllerEvent(slot, action, value=value))

    # ---- LED output -----------------------------------------------------
    def update_leds(self, deck_slot: int, state: DeckLedState):
        """Push one deck's LED state to the hardware, using whatever LED bindings the
        mapping has (built-in default, or none for an unmapped/partially-learned
        controller - LED feedback is best-effort and never required)."""
        if self._out_port is None:
            return
        m = self.mapping
        self._send_led(m.led_play.get(deck_slot), state.playing)
        self._send_led(m.led_cue.get(deck_slot), state.cue_lit)
        self._send_led(m.led_keylock.get(deck_slot), state.keylock)
        self._send_led(m.led_sync.get(deck_slot), state.synced)
        self._send_led(m.led_pfl.get(deck_slot), state.pfl)
        self._send_led(m.led_loop.get(deck_slot), state.loop_active)
        mode_name = state.pad_mode.name if state.pad_mode is not None else None
        for name, binding in m.led_pad_mode.get(deck_slot, {}).items():
            self._send_led(binding, name == mode_name)
        if deck_slot == 0:   # deck-independent LEDs go out with the first deck
            for index, binding in m.led_fx.items():
                self._send_led(binding, index < len(state.fx) and bool(state.fx[index]))
        layers = m.led_pad_layers.get(deck_slot)
        if layers:
            self._update_pad_layers(deck_slot, state, layers)
        else:
            pad_base = m.led_pad_base.get(deck_slot)
            if pad_base:
                # These notes are the hot cue pads (on/off LEDs, no colour): lit only in HOT
                # CUE mode, and switched off again in the other modes instead of staying stale.
                channel, first_note = pad_base
                hot_cue_mode = state.pad_mode is Action.PAD_MODE_HOTCUE
                for pad_index in range(MAX_PADS):
                    pad = state.hot_cue_pads.get(pad_index)
                    self._send_led((channel, first_note + pad_index), bool(hot_cue_mode and pad and pad.lit))
        vu = m.vu_cc.get(deck_slot)
        if vu is not None:
            self._send_cc(vu, int(round(max(0.0, min(1.0, state.vu)) * 127)))

    def _update_pad_layers(self, deck_slot: int, state: DeckLedState, layers: dict):
        """Pads that send (and light on) another note range per pad mode, plus a SHIFT
        layer: the current mode's notes show the pad state, every other mode's go dark."""
        mode_name = state.pad_mode.name if state.pad_mode is not None else None
        if self._pad_mode_shown.get(deck_slot) != mode_name:
            # the controller blanks its pads when its mode changes: resend them all now
            # instead of waiting for the slow refresh
            self._pad_mode_shown[deck_slot] = mode_name
            for bases in layers.values():
                for channel, first in bases:
                    for i in range(MAX_PADS):
                        self._led_sent.pop((channel, first + i), None)
        dim = self.mapping.pad_dim_velocity
        for name, bases in layers.items():
            active = name == mode_name
            for i in range(MAX_PADS):
                pad = state.hot_cue_pads.get(i) if active else None
                velocity = 0 if not (pad and pad.lit) else (127 if pad.bright else dim)
                for channel, first in bases:
                    self._send_note((channel, first + i), velocity)

    def _send_led(self, binding: tuple[int, int] | None, on: bool):
        self._send_note(binding, 127 if on else 0)

    def _send_note(self, binding: tuple[int, int] | None, velocity: int):
        if binding is None or self._out_port is None:
            return
        sent = self._led_sent.get(binding)
        now = time.monotonic()
        # the slow refresh is staggered per LED so the re-sends never go out as one burst
        resend = LED_RESEND_SEC + (binding[1] % 8) * 0.25
        if sent is not None and sent[0] == velocity and now - sent[1] < resend:
            return   # unchanged: don't resend (the LED loop calls this ~25x a second)
        channel, note = binding
        try:
            self._out_port.send(mido.Message("note_on", channel=channel, note=note, velocity=velocity))
            self._led_sent[binding] = (velocity, now)
        except Exception as exc:  # noqa: BLE001 - LED feedback must never take down the app
            self._led_sent.pop(binding, None)   # not delivered: try again on the next tick
            self._errors.error("MIDI LED output", exc)

    def _send_cc(self, binding: tuple[int, int], value: int):
        """Level meter (CC out): only changes go out, plus the same slow refresh."""
        key = ("cc", binding[0], binding[1])
        sent = self._led_sent.get(key)
        now = time.monotonic()
        if sent is not None and sent[0] == value and now - sent[1] < LED_RESEND_SEC:
            return
        try:
            self._out_port.send(mido.Message("control_change", channel=binding[0], control=binding[1], value=value))
            self._led_sent[key] = (value, now)
        except Exception as exc:  # noqa: BLE001
            self._led_sent.pop(key, None)
            self._errors.error("MIDI LED output", exc)

    def _send_init(self):
        """The mapping's opening SysEx (e.g. DDJ-FLX4: report all fader positions)."""
        data = list(self.mapping.init_sysex)
        if self._out_port is None or len(data) < 2:
            return
        if data[0] == 0xF0:
            data = data[1:]
        if data and data[-1] == 0xF7:
            data = data[:-1]
        try:
            self._out_port.send(mido.Message("sysex", data=data))
        except Exception as exc:  # noqa: BLE001 - optional, best-effort
            self._errors.error("MIDI init message", exc)

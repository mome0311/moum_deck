"""Hotplug detection + dynamic controller-to-slot assignment (F-01, F-02).

Any DJ controller can show up here, not just the two originally-targeted models: every
currently-visible MIDI input port is treated as a candidate controller, plus the one
HID device this app knows how to drive (Traktor Kontrol S2 MK3 - HID has no analogue of
MIDI's "just enumerate ports", so genuinely arbitrary HID controller support isn't
possible without per-device reverse engineering; MIDI controllers, which are the large
majority of DJ gear, are auto-recognized and playable via MIDI Learn even with zero
prior knowledge of the device - see controllers/midi_mapping.py).

Devices are assigned to "slot1"/"slot2" in the order they're first seen connected, and
freed when they disconnect - simple polling (interval-based) rather than native OS
hotplug notification, matching the existing error-handling requirement (reconnect is
noticed and recovered automatically).
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from ..audio.engine import Mixer
from ..config import AppSettings
from .hid_driver import GenericHidDriver, device_key, find_device_path
from .errorlog import RateLimitedLog
from .hid_mapping import HidMapping
from .led_state import LedMeter, compute_deck_led_state, test_led_state
from . import midi_driver
from .midi_driver import GenericMidiDriver
from .midi_mapping import MidiMapping, default_mapping_for_port, is_known_device, known_default_for_port
from .s2mk3 import S2Mk3Driver, default_s2mk3_mapping, with_s2mk3_defaults
from .session import ControllerSession

POLL_INTERVAL_SEC = 1.5
LED_REFRESH_INTERVAL_SEC = 0.04  # ~25 Hz: level meters on the controller need to move smoothly

SLOTS = ["slot1", "slot2"]
DECK_PAIRS: dict[str, tuple[str, str]] = {"slot1": ("1", "2"), "slot2": ("3", "4")}
S2MK3_CONTROLLER_ID = "hid:s2mk3"
# open_errors text of a saved mapping that does not load (cleared once it loads again)
MAPPING_ERROR_PREFIX = "saved mapping could not be read: "


@dataclass
class _ActiveController:
    slot: str
    driver: object
    session: ControllerSession
    kind: str    # "s2mk3" | "midi"
    label: str   # display name (MIDI port name, or "Traktor Kontrol S2 MK3")


@dataclass
class ControllerManager:
    mixer: Mixer
    settings: AppSettings
    on_status_change: callable = None  # (slot_key: str, connected: bool, label: str) -> None
    # (action name, deck_id, value) -> None: library browse / load requests from a
    # controller (BROWSE, BROWSE_PRESS, LOAD). Called from the driver thread.
    on_ui_action: callable = None

    def __post_init__(self):
        self._active: dict[str, _ActiveController] = {}
        self._slot_to_controller: dict[str, str] = {}
        self._running = False
        self._thread: threading.Thread | None = None
        self._led_thread: threading.Thread | None = None
        # re-entrant: on_status_change runs synchronously when a scan is triggered from the GUI
        # thread (refresh_now / register_hid_device), and its handler queries the manager
        # (slot_connected...) - a plain Lock deadlocked the app there
        self._lock = threading.RLock()
        self.open_errors: dict[str, str] = {}  # controller_id -> why it couldn't be opened
        # Serializes whole scans: refresh_now() (GUI thread) can run alongside the poll
        # thread, and a scan working from a device snapshot taken before a registration
        # would otherwise tear down the controller the other scan just set up.
        self._scan_lock = threading.Lock()
        # controller_id -> (until monotonic time, target or None). While active the LED
        # loop shows a test pattern instead of deck state: None = Identify (everything
        # blinks), a target = that one control's LED (Controller Setup "LED test").
        self._led_errors = RateLimitedLog()
        self._scan_errors = RateLimitedLog()
        # every device seen by the last scan, used or not: controller_id -> (kind, label)
        self._detected: dict[str, tuple[str, str]] = {}
        self._led_override: dict[str, tuple[float, str | None]] = {}
        self._meters: dict[tuple[str, int], LedMeter] = {}   # (controller id, deck slot) -> VU ballistics

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="controller-manager")
        self._thread.start()
        self._led_thread = threading.Thread(target=self._led_loop, daemon=True, name="controller-led-refresh")
        self._led_thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=POLL_INTERVAL_SEC + 1.0)
        if self._led_thread:
            self._led_thread.join(timeout=LED_REFRESH_INTERVAL_SEC + 1.0)
        with self._lock:
            for info in self._active.values():
                info.driver.stop()
                info.session.release_all()
            self._active.clear()
            self._slot_to_controller.clear()

    # ---- queries used by the UI -----------------------------------------------------
    def slot_connected(self, slot_key: str) -> bool:
        with self._lock:
            return slot_key in self._slot_to_controller

    def label_for_slot(self, slot_key: str) -> str:
        with self._lock:
            cid = self._slot_to_controller.get(slot_key)
            return self._active[cid].label if cid else "Not connected"

    def controller_for_slot(self, slot_key: str) -> str | None:
        with self._lock:
            return self._slot_to_controller.get(slot_key)

    def kind_for_slot(self, slot_key: str) -> str | None:
        with self._lock:
            cid = self._slot_to_controller.get(slot_key)
            return self._active[cid].kind if cid else None

    def driver_for_slot(self, slot_key: str):
        with self._lock:
            cid = self._slot_to_controller.get(slot_key)
            return self._active[cid].driver if cid else None

    def connected_controllers(self) -> list[tuple[str, str, str]]:
        """[(controller_id, kind, label), ...] for the output-device settings dialog."""
        with self._lock:
            return [(cid, info.kind, info.label) for cid, info in self._active.items()]

    def driver_for_controller(self, controller_id: str):
        with self._lock:
            info = self._active.get(controller_id)
            return info.driver if info else None

    def slot_for_controller(self, controller_id: str) -> str | None:
        with self._lock:
            info = self._active.get(controller_id)
            return info.slot if info else None

    # ---- which devices are used (Preferences > Devices) ------------------------------
    def device_enabled(self, cid: str, kind: str, label: str) -> bool:
        """The user's choice, else the default: supported controllers, registered HID
        devices and MIDI ports with a learned mapping are used; any other MIDI port is
        ignored. Audio interfaces often expose a MIDI port too, and claiming it as a
        controller took one of the two deck slots away from the real controller."""
        choice = self.settings.device_enabled.get(cid)
        if choice is not None:
            return bool(choice)
        if kind != "midi":
            return True
        return (is_known_device(label)
                or label in self.settings.custom_midi_mappings)

    def detected_devices(self) -> list[tuple[str, str, str, bool, bool]]:
        """[(controller_id, kind, label, enabled, in_use), ...] for every device the last
        scan found, used or not."""
        with self._lock:
            detected = dict(self._detected)
            active = set(self._active)
        return [(cid, kind, label, self.device_enabled(cid, kind, label), cid in active)
                for cid, (kind, label) in sorted(detected.items(), key=lambda kv: kv[1][1].lower())]

    def midi_unavailable(self) -> str | None:
        """Why no MIDI controller can be used at all (the MIDI library did not load), None
        when MIDI works. HID controllers are not affected."""
        return midi_driver.backend_problem()

    def midi_library_missing(self) -> bool:
        """midi_unavailable() is because the MIDI library could not be loaded at all."""
        return midi_driver.backend_missing()

    def set_device_enabled(self, cid: str, enabled: bool):
        self.settings.device_enabled[cid] = bool(enabled)
        self.settings.save()
        self.refresh_now()

    def register_hid_device(self, device: dict) -> str:
        """Register an arbitrary HID controller picked in Controller Setup (hidapi
        enumerate() entry) so it gets a driver and can be calibrated. Returns its id."""
        vid, pid, iface = device["vendor_id"], device["product_id"], device.get("interface_number", -1)
        if (vid, pid) == (default_s2mk3_mapping().vendor_id, default_s2mk3_mapping().product_id):
            cid = S2MK3_CONTROLLER_ID  # already handled natively; nothing to register
        else:
            cid = device_key(vid, pid, iface)
            if cid not in self.settings.custom_hid_mappings:
                mapping = HidMapping(name=(device.get("product_string") or cid).strip(), vendor_id=vid,
                                     product_id=pid, interface_number=iface,
                                     usage_page=device.get("usage_page") or 0)
                self.settings.custom_hid_mappings[cid] = mapping.to_dict()
                self.settings.save()
        self.refresh_now()
        return cid

    def identify(self, controller_id: str, seconds: float = 2.0):
        """Blink every LED the driver can light, so the user can tell which physical
        controller a Settings row refers to."""
        self._led_override[controller_id] = (time.monotonic() + seconds, None)

    def led_test(self, controller_id: str, target: str, seconds: float = 1.5):
        self._led_override[controller_id] = (time.monotonic() + seconds, target)

    def set_controller_slot(self, controller_id: str, slot: str):
        """Move a connected controller to the other deck pair (Settings > Controllers and
        decks, "A · B" / "C · D"). A controller already on that slot swaps over. The
        choice is remembered (ControllerConfig.deck_ids) and honoured on reconnect."""
        if slot not in SLOTS:
            return
        with self._lock:
            info = self._active.get(controller_id)
            if info is None or info.slot == slot:
                return
            other_cid = self._slot_to_controller.get(slot)
            moves = [(controller_id, slot)]
            if other_cid:
                moves.append((other_cid, info.slot))
            snapshots = []
            for cid, _new in moves:
                a = self._active[cid]
                snapshots.append((cid, a.kind, a.label, getattr(a.driver, "device_path", None)))
                self._teardown_locked(cid)
            for (cid, kind, label, path), (_c, new_slot) in zip(snapshots, moves):
                self._remember_slot(cid, kind, new_slot)
                self._setup_locked(cid, kind, label, new_slot, path)
        self.settings.save()

    def _remember_slot(self, cid: str, kind: str, slot: str):
        from ..config import ControllerConfig

        config = next((c for c in self.settings.controllers if c.controller_id == cid), None)
        if config is None:
            config = ControllerConfig(controller_id=cid, kind=kind)
            self.settings.controllers.append(config)
        config.deck_ids = list(DECK_PAIRS[slot])

    def _preferred_slot(self, cid: str) -> str | None:
        config = next((c for c in self.settings.controllers if c.controller_id == cid), None)
        if config is None or not config.deck_ids:
            return None
        return next((s for s, pair in DECK_PAIRS.items() if list(pair) == list(config.deck_ids)), None)

    def refresh_now(self):
        """Re-scan immediately instead of waiting for the next poll (e.g. right after
        registering a device, so Controller Setup can start calibrating it)."""
        self._check_devices()

    # ---- polling -----------------------------------------------------
    def _poll_loop(self):
        while self._running:
            try:
                self._check_devices()
            except Exception as exc:  # noqa: BLE001 - this thread is all of hotplug: it must outlive any one bad scan
                self._scan_errors.error("controller scan", exc)
            time.sleep(POLL_INTERVAL_SEC)

    def _check_devices(self):
        with self._scan_lock:
            self._scan()

    def _scan(self):
        present: dict[str, tuple[str, str, bytes | None]] = {}  # controller_id -> (kind, label, hid path)
        for port_name in GenericMidiDriver.list_ports():
            present[f"midi:{port_name}"] = ("midi", port_name, None)
        s2_path = S2Mk3Driver.find_device_path()
        if s2_path is not None:
            present[S2MK3_CONTROLLER_ID] = ("s2mk3", "Traktor Kontrol S2 MK3", s2_path)
        unreadable: set[str] = set()
        for cid, mapping_dict in list(self.settings.custom_hid_mappings.items()):
            if cid == S2MK3_CONTROLLER_ID:
                continue
            try:
                mapping = HidMapping.from_dict(mapping_dict)
                path = find_device_path(mapping)
            except Exception as exc:  # noqa: BLE001 - a broken saved mapping: skip that device, scan the rest
                self.open_errors[cid] = f"{MAPPING_ERROR_PREFIX}{exc}"
                self._scan_errors.error(f"saved mapping of {cid}", exc)
                unreadable.add(cid)
                continue
            if path is not None:
                present[cid] = ("hid", mapping.name, path)
        # a mapping that reads again (or was removed) takes its error with it, even when the
        # device is not plugged in (then _setup_locked never runs to clear it)
        for cid in [c for c, why in self.open_errors.items()
                    if why.startswith(MAPPING_ERROR_PREFIX) and c not in unreadable]:
            self.open_errors.pop(cid, None)
        detected = {cid: (kind, label) for cid, (kind, label, _p) in present.items()}
        present = {cid: v for cid, v in present.items() if self.device_enabled(cid, v[0], v[1])}

        with self._lock:
            self._detected = detected
            for cid in list(self._active):
                # a driver whose I/O thread died (read error) is recreated like a replug
                if cid not in present or getattr(self._active[cid].driver, "failed", False):
                    self._teardown_locked(cid)
            # controllers with a remembered deck pair first, so they get it back
            ordered = sorted(present.items(), key=lambda kv: self._preferred_slot(kv[0]) is None)
            for cid, (kind, label, path) in ordered:
                if cid in self._active:
                    continue
                preferred = self._preferred_slot(cid)
                slot = (preferred if preferred and preferred not in self._slot_to_controller
                        else self._free_slot_locked())
                if slot is None:
                    continue  # only 2 controller slots in stage 1; extra devices are ignored
                self._setup_locked(cid, kind, label, slot, path)

    def _free_slot_locked(self) -> str | None:
        for slot in SLOTS:
            if slot not in self._slot_to_controller:
                return slot
        return None

    def _setup_locked(self, cid: str, kind: str, label: str, slot: str, hid_path):
        try:
            driver, session = self._make_driver_locked(cid, kind, label, slot, hid_path)
            driver.start()
        except Exception as exc:  # noqa: BLE001 - e.g. another DJ app holds the device
            # exclusively, or a saved mapping no longer loads. Uncaught, this would kill the
            # polling thread and stop all hotplug detection; record it for Controller Setup to
            # show and retry next poll.
            self.open_errors[cid] = str(exc)
            return
        self.open_errors.pop(cid, None)

        self._active[cid] = _ActiveController(slot=slot, driver=driver, session=session, kind=kind, label=label)
        self._slot_to_controller[slot] = cid
        if self.on_status_change:
            self.on_status_change(slot, True, label)

    def _make_driver_locked(self, cid: str, kind: str, label: str, slot: str, hid_path):
        deck_ids = DECK_PAIRS[slot]
        session = ControllerSession(cid, self.mixer, deck_ids, on_ui_action=self.on_ui_action)

        if kind in ("s2mk3", "hid"):
            saved = self.settings.custom_hid_mappings.get(cid)
            mapping = HidMapping.from_dict(saved) if saved else None
            if mapping is not None and kind == "s2mk3":
                # fill every control the user hasn't calibrated from the factory map
                mapping = with_s2mk3_defaults(mapping)
            driver_cls = S2Mk3Driver if kind == "s2mk3" else GenericHidDriver
            driver = driver_cls(cid, hid_path, session.handle, mapping=mapping,
                                on_learned=lambda _t, c=cid: self._persist_hid_mapping(c))
        else:
            mapping_dict = self.settings.custom_midi_mappings.get(label)
            mapping = MidiMapping.from_dict(mapping_dict) if mapping_dict else default_mapping_for_port(label)
            if mapping_dict:
                known = known_default_for_port(label)
                if known is not None:
                    # a mapping saved by an older version: give it the LED / 14-bit extras
                    mapping.fill_missing_from(known)
            driver = GenericMidiDriver(cid, label, mapping, session.handle,
                                        on_learned=lambda _t, p=label: self._persist_midi_mapping(p))
        return driver, session

    def _teardown_locked(self, cid: str):
        info = self._active.pop(cid)
        info.driver.stop()
        info.session.release_all()   # unplugged mid-gesture: don't leave the deck scratching/previewing
        del self._slot_to_controller[info.slot]
        if self.on_status_change:
            self.on_status_change(info.slot, False, "")

    def _persist_hid_mapping(self, controller_id: str):
        with self._lock:
            info = self._active.get(controller_id)
            if info is not None:
                self.settings.custom_hid_mappings[controller_id] = info.driver.mapping.to_dict()
        self.settings.save()

    def _persist_midi_mapping(self, port_name: str):
        with self._lock:
            for info in self._active.values():
                if info.kind == "midi" and info.label == port_name:
                    self.settings.custom_midi_mappings[port_name] = info.driver.mapping.to_dict()
                    break
        self.settings.save()

    # ---- LED refresh -----------------------------------------------------
    def _refresh_leds(self, cid: str, info: "_ActiveController", now: float):
        update_leds = getattr(info.driver, "update_leds", None)
        if update_leds is None:
            return
        override = self._led_override.get(cid)
        if override and override[0] < now:
            self._led_override.pop(cid, None)
            override = None
        states = []
        for slot_index, deck_id in enumerate(DECK_PAIRS[info.slot]):
            try:
                if override:
                    state = test_led_state(override[1], slot_index, blink_on=int(now * 4) % 2 == 0)
                else:
                    deck = self.mixer.decks[deck_id]
                    state = compute_deck_led_state(deck, info.session.pad_mode.get(slot_index))
                    state.pfl = bool(self.mixer.channels[deck_id].cue_controllers)
                    state.fx = tuple(self.mixer.fx.enabled)
                    meter = self._meters.setdefault((cid, slot_index), LedMeter())
                    state.vu, state.clip = meter.update(state.vu, state.clip, now)
            except Exception as exc:  # noqa: BLE001 - one deck failing must not skip the other
                self._led_errors.error(f"LED state of {cid}", exc)
                continue
            states.append((slot_index, state))
        # A driver that shares one output report between the decks (S2 MK3) takes both decks
        # at once and writes a single, complete frame per tick.
        update_all = getattr(info.driver, "update_all_leds", None)
        try:
            if update_all is not None:
                update_all(states)
                return
        except Exception as exc:  # noqa: BLE001
            self._led_errors.error(f"LED output of {cid}", exc)
            return
        for slot_index, state in states:
            try:
                update_leds(slot_index, state)
            except Exception as exc:  # noqa: BLE001 - one deck's LEDs failing must not skip the others
                self._led_errors.error(f"LED output of {cid}", exc)

    def _led_loop(self):
        """Continuously mirrors deck state (play/cue/keylock/hot cues) onto whichever
        controller LEDs are wired up. A no-op for any driver that doesn't implement
        `update_leds` or whose hardware output never opened."""
        while self._running:
            with self._lock:
                items = list(self._active.items())
            now = time.monotonic()
            for cid, info in items:
                try:
                    self._refresh_leds(cid, info, now)
                except Exception as exc:  # noqa: BLE001 - LED output is best-effort and must never end this thread
                    self._led_errors.error(f"LED refresh of {cid}", exc)
            time.sleep(LED_REFRESH_INTERVAL_SEC)

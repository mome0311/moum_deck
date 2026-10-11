"""HID report handling only evaluates the bindings whose bytes changed: it must produce
exactly the events of evaluating every binding on every report."""
import random

from moum_deck.controllers.hid_mapping import HidBinding, KIND_BUTTON
from moum_deck.controllers.s2mk3 import S2Mk3Driver, default_s2mk3_mapping


class _EvaluateEverything(S2Mk3Driver):
    def _changed_entries(self, report_id, prev, report):
        return self._entries_for(report_id)


def _driver(cls, events):
    drv = cls("hid:test", b"unused", events.append, mapping=default_s2mk3_mapping())
    drv._started_at -= 10          # past the baseline window: first reports count as input
    return drv


def _random_reports(seed, count=1500):
    rng = random.Random(seed)
    mapping = default_s2mk3_mapping()
    sizes = {}
    for b in mapping.bindings.values():
        sizes[b.report_id] = max(sizes.get(b.report_id, 0), b.byte_offset + 2)
    ids = [i for i in sizes if i is not None]
    state = {i: bytearray(sizes[i]) for i in ids}
    out = []
    for _ in range(count):
        i = rng.choice(ids)
        r = state[i]
        r[0] = i
        for _ in range(rng.choice([0, 1, 1, 2, 5])):
            r[rng.randrange(1, len(r))] = rng.randrange(256) if rng.random() < 0.5 else rng.choice([0, 1, 2, 0x80, 0xFF])
        out.append(bytes(r))
    return out


def test_changed_bytes_dispatch_equals_evaluating_every_binding():
    fast_events, slow_events = [], []
    fast, slow = _driver(S2Mk3Driver, fast_events), _driver(_EvaluateEverything, slow_events)
    for report in _random_reports(1):
        fast.handle_report(report)
        slow.handle_report(report)
    assert fast_events == slow_events
    assert len(fast_events) > 50          # the random input really did press / move things
    assert fast._last_raw == slow._last_raw


def test_bindings_added_later_are_picked_up():
    events = []
    drv = _driver(S2Mk3Driver, events)
    report = bytearray(40)
    report[0] = 1
    drv.handle_report(bytes(report))
    # a new binding on an unused byte, learned while the driver is running
    drv.mapping.set_binding("0:PLAY_PAUSE", HidBinding(report_id=1, byte_offset=35, kind=KIND_BUTTON, bit=3))
    drv.handle_report(bytes(report))              # index rebuilt: every binding is evaluated again
    events.clear()
    report[35] |= 1 << 3
    drv.handle_report(bytes(report))
    assert [e.action.name for e in events] == ["PLAY_PAUSE"]


def test_unnumbered_device_button_on_byte_zero_keeps_working():
    """Without numbered reports byte 0 is data: every press and release must arrive."""
    from moum_deck.controllers.actions import Action
    from moum_deck.controllers.hid_driver import GenericHidDriver
    from moum_deck.controllers.hid_mapping import HidMapping

    events = []
    mapping = HidMapping(name="t", bindings={"0:PLAY_PAUSE": HidBinding(None, 0, KIND_BUTTON, bit=0)})
    drv = GenericHidDriver("hid:t", b"", events.append, mapping=mapping)
    drv._started_at -= 10
    for r in ([0, 0, 0], [1, 0, 0], [0, 0, 0], [1, 0, 0], [0, 0, 0], [1, 0, 0]):
        drv._dispatch(bytes(r))
    assert sum(1 for e in events if e.action is Action.PLAY_PAUSE) == 3

"""HID calibration (learn-by-moving) and mapping dispatch, fed with synthetic reports so
no hardware is needed. Report shapes mirror what the real S2 MK3 sends: numbered
reports, with a free-running counter byte in the button report."""
from moum_deck.controllers.actions import Action
from moum_deck.controllers.hid_driver import GenericHidDriver
from moum_deck.controllers.hid_mapping import (
    KIND_ABSOLUTE, KIND_BUTTON, KIND_ENCODER, HidBinding, HidLearner, HidMapping, NoiseProfile,
    encoder_delta,
)

REPORT_LEN = 16


def _report(report_id: int, **bytes_at) -> bytes:
    r = bytearray(REPORT_LEN)
    r[0] = report_id
    for k, v in bytes_at.items():
        r[int(k[1:])] = v
    return bytes(r)


def _idle_noise(counter_byte=12) -> NoiseProfile:
    noise = NoiseProfile()
    for i in range(20):
        noise.feed(_report(1, **{f"b{counter_byte}": i}))
        noise.feed(_report(2))
    return noise


def test_idle_step_marks_counter_bytes_noisy_and_detects_numbered_reports():
    noise = _idle_noise()
    assert noise.is_noisy(1, 12)
    assert not noise.is_noisy(1, 2)
    assert noise.numbered_reports


def test_held_button_is_learned_ignoring_counter():
    noise = _idle_noise()
    learner = HidLearner("0:PLAY_PAUSE", noise)
    done = False
    for i in range(5):
        done = learner.feed(_report(1, b2=0x08, b12=50 + i))  # counter keeps running
        if done:
            break
    assert done
    b = learner.result
    assert (b.report_id, b.byte_offset, b.bit, b.kind) == (1, 2, 3, KIND_BUTTON)


def test_press_release_is_learned_when_device_only_reports_changes():
    learner = HidLearner("1:CUE", NoiseProfile())  # idle step saw nothing at all
    assert not learner.feed(_report(1))
    assert not learner.feed(_report(1, b5=0x20))
    assert learner.feed(_report(1))
    assert (learner.result.byte_offset, learner.result.bit) == (5, 5)


def test_unprofiled_counter_is_not_mistaken_for_a_held_button():
    learner = HidLearner("0:SYNC", NoiseProfile())
    for i in range(1, 40):
        assert not learner.feed(_report(1, b12=i))
    assert learner.result is None


def test_fader_two_byte_little_endian_with_learned_range():
    learner = HidLearner("0:CHANNEL_VOLUME", _idle_noise())
    learner.feed(_report(2, b6=0x00, b7=0x00))
    for v in range(0, 4096, 37):
        learner.feed(_report(2, b6=v & 0xFF, b7=v >> 8))
    learner.feed(_report(2, b6=0xFF, b7=0x0F))
    b = learner.finish()
    assert (b.kind, b.report_id, b.byte_offset, b.width, b.big_endian) == (KIND_ABSOLUTE, 2, 6, 2, False)
    assert (b.raw_min, b.raw_max) == (0, 4095)


def test_knob_two_byte_big_endian():
    learner = HidLearner("G:CROSSFADER", _idle_noise())
    for v in range(0, 1024, 13):
        learner.feed(_report(2, b8=v >> 8, b9=v & 0xFF))
    b = learner.finish()
    assert (b.byte_offset, b.width, b.big_endian) == (8, 2, True)


def test_single_byte_knob():
    noise = NoiseProfile()
    for _ in range(10):
        noise.feed(_report(2, b3=10))  # knob resting at 10 during the idle step
    learner = HidLearner("0:FILTER", noise)
    for v in range(10, 250, 5):
        learner.feed(_report(2, b3=v))
    b = learner.finish()
    assert (b.byte_offset, b.width, b.raw_min, b.raw_max) == (3, 1, 10, 245)


def test_finish_without_movement_returns_none():
    learner = HidLearner("0:EQ_LOW", _idle_noise())
    learner.feed(_report(2))
    assert learner.finish() is None


def test_jog_learned_as_encoder_with_12_bit_wrap():
    learner = HidLearner("0:JOG_MOVE", _idle_noise())
    for v in range(3900, 4096 + 300, 11):
        v %= 4096
        learner.feed(_report(2, b1=v & 0xFF, b2=v >> 8))
    b = learner.finish()
    assert (b.kind, b.width, b.wrap) == (KIND_ENCODER, 2, 4096)


def test_encoder_delta_wraps_both_directions():
    b = HidBinding(report_id=2, byte_offset=1, kind=KIND_ENCODER, width=2, wrap=4096)
    assert encoder_delta(b, 4090, 4) > 0   # forward across the wrap point
    assert encoder_delta(b, 4, 4090) < 0   # backward across it
    assert abs(encoder_delta(b, 0, 4096 // 4) - 1.8 / 4) < 1e-9


def _driver_with(bindings: dict) -> tuple[GenericHidDriver, list]:
    events = []
    driver = GenericHidDriver("hid:test", b"fake", events.append, HidMapping(name="t", bindings=bindings))
    return driver, events


def test_dispatch_button_fires_on_press_edge_only():
    driver, events = _driver_with({"0:PLAY_PAUSE": HidBinding(1, 2, KIND_BUTTON, bit=3)})
    driver.handle_report(_report(1))
    driver.handle_report(_report(1, b2=0x08))
    driver.handle_report(_report(1, b2=0x08))  # still held
    driver.handle_report(_report(1))           # released
    assert [(e.deck_slot, e.action) for e in events] == [(0, Action.PLAY_PAUSE)]


def test_dispatch_button_held_at_startup_does_not_fire():
    driver, events = _driver_with({"0:PLAY_PAUSE": HidBinding(1, 2, KIND_BUTTON, bit=3)})
    driver.handle_report(_report(1, b2=0x08))
    assert events == []


def test_dispatch_pad_press_carries_pad_index():
    driver, events = _driver_with({"1:PAD_PRESS:5": HidBinding(1, 7, KIND_BUTTON, bit=0)})
    driver.handle_report(_report(1))
    driver.handle_report(_report(1, b7=0x01))
    assert (events[0].deck_slot, events[0].action, events[0].value) == (1, Action.PAD_PRESS, 5.0)


def test_dispatch_absolute_bipolar_and_unipolar():
    driver, events = _driver_with({
        "0:TEMPO_FADER": HidBinding(2, 4, KIND_ABSOLUTE, width=1, raw_min=0, raw_max=200),
        "0:CHANNEL_VOLUME": HidBinding(2, 5, KIND_ABSOLUTE, width=1, raw_min=0, raw_max=200),
    })
    driver.handle_report(_report(2, b4=200, b5=100))
    by_action = {e.action: e.value for e in events}
    assert by_action[Action.TEMPO_FADER] == 1.0
    assert by_action[Action.CHANNEL_VOLUME] == 0.5


def test_dispatch_jog_touch_reports_both_edges():
    driver, events = _driver_with({"0:JOG_TOUCH": HidBinding(1, 3, KIND_BUTTON, bit=1)})
    driver.handle_report(_report(1))
    driver.handle_report(_report(1, b3=0x02))
    driver.handle_report(_report(1))
    assert [e.value for e in events if e.action is Action.JOG_TOUCH] == [0.0, 1.0, 0.0]


def test_bindings_ignore_reports_with_other_ids():
    driver, events = _driver_with({"0:FILTER": HidBinding(2, 3, KIND_ABSOLUTE, width=1)})
    driver.handle_report(_report(1, b3=77))
    assert events == []


def test_driver_learning_flow_stores_binding_and_notifies():
    learned = []
    driver = GenericHidDriver("hid:test", b"fake", lambda e: None, HidMapping(name="t"), on_learned=learned.append)
    driver.noise = _idle_noise()
    driver.start_learning("0:KEYLOCK_TOGGLE")
    for i in range(4):
        driver.handle_report(_report(1, b4=0x40, b12=i))
    assert learned == ["0:KEYLOCK_TOGGLE"]
    assert not driver.is_learning
    assert driver.mapping.bindings["0:KEYLOCK_TOGGLE"].bit == 6


def test_relearning_same_control_moves_it_to_the_new_target():
    m = HidMapping(name="t")
    m.set_binding("0:SYNC", HidBinding(1, 2, KIND_BUTTON, bit=5))
    m.set_binding("0:CUE", HidBinding(1, 2, KIND_BUTTON, bit=5))
    assert set(m.bindings) == {"0:CUE"}


def test_mapping_round_trips_through_dict():
    m = HidMapping(name="X", vendor_id=1, product_id=2, interface_number=3, usage_page=0xFF01,
                   bindings={"0:CUE": HidBinding(1, 2, KIND_BUTTON, bit=2),
                             "G:CROSSFADER": HidBinding(2, 8, KIND_ABSOLUTE, width=2, raw_min=5, raw_max=4000)})
    again = HidMapping.from_dict(m.to_dict())
    assert again == m

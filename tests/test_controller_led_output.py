"""Driver-level LED protocol translation, exercised with fake ports/devices so no real
MIDI or HID hardware is needed (T_ENVIRONMENT: hardware-free automated tests)."""
from moum_deck.controllers.actions import Action
from moum_deck.controllers.led_state import DeckLedState, HotCueLed
from moum_deck.controllers.midi_driver import GenericMidiDriver
from moum_deck.controllers.midi_mapping import default_mapping_for_port
from moum_deck.controllers.s2mk3 import LED_BYTE_PLAY, LED_COLORS, LED_DIM, LED_OFF, LED_ON, LED_PAD_BASE, S2Mk3Driver


class FakeMidiOutPort:
    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)


class FakeHidDevice:
    def __init__(self):
        self.written = []

    def write(self, payload):
        self.written.append(payload)


def _hot_cue_pads(lit_index=None, color="#3B82F6"):
    pads = {i: HotCueLed(lit=False) for i in range(8)}
    if lit_index is not None:
        pads[lit_index] = HotCueLed(lit=True, color=color)
    return pads


def _ddj400_driver():
    mapping = default_mapping_for_port("Pioneer DDJ-400")
    return GenericMidiDriver("ctrl1", "fake-port", mapping, on_event=lambda e: None)


def test_ddj400_update_leds_sends_play_note_on():
    driver = _ddj400_driver()
    fake_port = FakeMidiOutPort()
    driver._out_port = fake_port

    state = DeckLedState(loaded=True, playing=True, cue_lit=True, keylock=False, quantize=True,
                          loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=_hot_cue_pads())
    driver.update_leds(deck_slot=0, state=state)

    play_channel, play_note = driver.mapping.led_play[0]
    play_messages = [m for m in fake_port.sent if m.type == "note_on" and m.note == play_note and m.channel == play_channel]
    assert len(play_messages) == 1
    assert play_messages[0].velocity == 127


def test_ddj400_update_leds_lights_correct_pad():
    driver = _ddj400_driver()
    fake_port = FakeMidiOutPort()
    driver._out_port = fake_port

    state = DeckLedState(loaded=True, playing=False, cue_lit=True, keylock=False, quantize=True,
                          loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE,
                          hot_cue_pads=_hot_cue_pads(lit_index=3))
    driver.update_leds(deck_slot=1, state=state)

    pad_channel, pad_base_note = driver.mapping.led_pad_base[1]
    lit = [m for m in fake_port.sent if m.type == "note_on" and m.velocity == 127 and m.channel == pad_channel]
    assert (pad_base_note + 3) in [m.note for m in lit]


def test_ddj400_update_leds_is_noop_without_output_port():
    driver = _ddj400_driver()
    assert driver._out_port is None
    state = DeckLedState(loaded=False, playing=False, cue_lit=False, keylock=False, quantize=True,
                          loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=_hot_cue_pads())
    driver.update_leds(deck_slot=0, state=state)  # must not raise


def test_s2mk3_update_leds_sets_play_byte():
    driver = S2Mk3Driver("ctrl2", device_path=b"fake", on_event=lambda e: None)
    fake_device = FakeHidDevice()
    driver._device = fake_device

    state = DeckLedState(loaded=True, playing=True, cue_lit=False, keylock=False, quantize=True,
                          loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=_hot_cue_pads())
    driver.update_leds(deck_slot=0, state=state)

    assert len(fake_device.written) == 1
    report = fake_device.written[0]
    assert report[LED_BYTE_PLAY[0]] == LED_ON


def test_s2mk3_update_leds_lights_pad_with_nearest_palette_color():
    driver = S2Mk3Driver("ctrl2", device_path=b"fake", on_event=lambda e: None)
    fake_device = FakeHidDevice()
    driver._device = fake_device

    state = DeckLedState(loaded=True, playing=False, cue_lit=False, keylock=False, quantize=True,
                          loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE,
                          hot_cue_pads=_hot_cue_pads(lit_index=2, color="#40ff40"))
    driver.update_leds(deck_slot=1, state=state)

    report = fake_device.written[0]
    # The hardware only has a small fixed pad palette (not true RGB) - "#40ff40" should
    # resolve to the closest entry, lightgreen, not be dropped or left off.
    assert report[LED_PAD_BASE[1] + 2] == LED_COLORS["lightgreen"] | 0x03   # full brightness
    # Every other pad on this deck must stay off.
    assert report[LED_PAD_BASE[1] + 0] == LED_OFF
    assert report[LED_PAD_BASE[1] + 1] == LED_OFF


def test_s2mk3_update_leds_does_not_clobber_the_other_deck():
    """manager.py calls update_leds() once per deck per refresh tick (2 calls, one per
    deck, sharing a single output report) - deck 1's update must not turn off LEDs that
    deck 0's update just set, and vice versa."""
    driver = S2Mk3Driver("ctrl2", device_path=b"fake", on_event=lambda e: None)
    fake_device = FakeHidDevice()
    driver._device = fake_device

    deck0_playing = DeckLedState(loaded=True, playing=True, cue_lit=False, keylock=False, quantize=True,
                                  loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=_hot_cue_pads())
    deck1_idle = DeckLedState(loaded=True, playing=False, cue_lit=False, keylock=False, quantize=True,
                               loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=_hot_cue_pads())
    driver.update_leds(deck_slot=0, state=deck0_playing)
    driver.update_leds(deck_slot=1, state=deck1_idle)

    last_report = fake_device.written[-1]
    assert last_report[LED_BYTE_PLAY[0]] == LED_ON, "deck 0's PLAY LED must still be on after deck 1's update"
    assert last_report[LED_BYTE_PLAY[1]] == LED_DIM    # idle buttons glow dimly


def test_s2mk3_update_leds_is_noop_without_device():
    driver = S2Mk3Driver("ctrl2", device_path=b"fake", on_event=lambda e: None)
    assert driver._device is None
    state = DeckLedState(loaded=False, playing=False, cue_lit=False, keylock=False, quantize=True,
                          loop_active=False, pad_mode=Action.PAD_MODE_HOTCUE, hot_cue_pads=_hot_cue_pads())
    driver.update_leds(deck_slot=0, state=state)  # must not raise


def test_s2mk3_stop_never_closes_the_device_under_a_running_led_write():
    import threading
    import time as _time

    events = []

    class SlowDevice:
        closed = False

        def write(self, payload):
            events.append("write-start")
            assert not self.closed, "write on a closed handle"
            _time.sleep(0.05)
            assert not self.closed, "handle closed during the write"
            events.append("write-end")

        def close(self):
            self.closed = True
            events.append("close")

    driver = S2Mk3Driver("ctrl3", device_path=b"fake", on_event=lambda e: None)
    dev = SlowDevice()
    driver._device = dev
    errors = []
    writer = threading.Thread(target=lambda: errors.append(driver.send_led_report(b"\x80" * 10)))
    writer.start()
    _time.sleep(0.01)                                       # the write is in progress
    driver.stop()
    writer.join()
    assert events == ["write-start", "write-end", "close"]
    assert driver._device is None and dev.closed
    assert driver.send_led_report(b"\x80" * 10) is False    # later writes are no-ops
    assert driver.led_write_failures == 0

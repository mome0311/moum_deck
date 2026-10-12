"""macOS controller check: can moum deck see and use the connected DJ controller?

Run from the repository root (the folder that has run_moum_deck.command):

    venv/bin/python tools/mac_controller_check.py

Options:
    --seconds N      how long to listen for input reports (default 5)
    --interactive    after the automatic checks, show every control you touch for 30 s
    --no-led         skip the LED blink test
    --no-audio       skip opening the controller's audio output (a SILENT stream is used)
    --data-dir DIR   settings folder for this check (default: a new temporary folder;
                     the real moum deck settings are never read or written)

It never plays sound: the audio check opens the output with all-zero samples only.
Prints plain Japanese results; exit code 0 = everything needed works, 1 = a problem,
2 = no supported controller connected.
"""
from __future__ import annotations

import argparse
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"

NI_VENDOR_ID = 0x17CC
KNOWN_MIDI_HINTS = ("DDJ-400", "DDJ400", "DDJ-FLX4", "DDJFLX4", "DDJ FLX4", "Kontrol S2 MK3")


def input_monitoring_help() -> str:
    """The app's own guidance, worded for this macOS version, in Japanese."""
    from moum_deck.ui import i18n
    from moum_deck.ui.mac_permissions import input_monitoring_hint

    i18n.set_language("ja")
    return "入力監視の許可が必要な可能性があります。" + input_monitoring_hint()


class Report:
    def __init__(self):
        self.problems = 0

    @staticmethod
    def section(title: str):
        print()
        print(f"== {title} ==")

    @staticmethod
    def ok(text: str):
        print(f"  [OK]   {text}")

    @staticmethod
    def info(text: str):
        print(f"  [情報] {text}")

    @staticmethod
    def warn(text: str):
        print(f"  [注意] {text}")

    def ng(self, text: str):
        self.problems += 1
        print(f"  [NG]   {text}")


def check_hid(r: Report):
    r.section("1. HID（Traktor Kontrol S2 MK3 など）")
    from moum_deck.controllers import hid_driver
    from moum_deck.controllers.s2mk3 import S2Mk3Driver

    if not hid_driver.HID_AVAILABLE:
        r.ng("HID ライブラリを読み込めませんでした（HID のコントローラーは使えません）")
        return None
    loaded = hid_driver.loaded_hidapi_file()
    bundled = str(hid_driver.BUNDLED_MAC_HIDAPI.resolve())
    if loaded and Path(loaded).resolve() == Path(bundled):
        r.ok("アプリ同梱の HID ライブラリ（hidapi）を読み込みました")
    elif loaded:
        r.warn(f"同梱ではない HID ライブラリを読み込みました: {Path(loaded).name}（動作はします）")
    else:
        r.ok("HID ライブラリを読み込みました")

    import hid
    ni = hid.enumerate(NI_VENDOR_ID, 0)
    if not ni:
        r.info("Native Instruments の HID 機器は見つかりませんでした（S2 MK3 は未接続）")
    for d in ni:
        r.info(f"見つかった機器: {d.get('product_string')} (product 0x{d['product_id']:04x}, "
               f"interface {d.get('interface_number')}, usage page 0x{d.get('usage_page') or 0:04x})")
    path = S2Mk3Driver.find_device_path()
    if path is not None:
        r.ok("Traktor Kontrol S2 MK3 を HID 機器として認識しました")
    return path


def check_midi(r: Report) -> list[str]:
    r.section("2. MIDI")
    try:
        import mido
        ins, outs = mido.get_input_names(), mido.get_output_names()
    except Exception as exc:  # noqa: BLE001 - report any backend failure plainly
        r.ng(f"MIDI を使えません: {exc}")
        return []
    r.info(f"入力ポート: {ins or 'なし'}")
    r.info(f"出力ポート: {outs or 'なし'}")
    for name in ins:
        if any(h.lower() in name.lower() for h in KNOWN_MIDI_HINTS):
            r.ok(f"対応機種の MIDI ポートがあります: {name}")
    return ins


def check_audio(r: Report, open_stream: bool):
    r.section("3. 音声出力（Core Audio）※音は出しません")
    import sounddevice as sd

    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception as exc:  # noqa: BLE001
        r.ng(f"音声デバイスを列挙できません: {exc}")
        return
    outs = [(i, d) for i, d in enumerate(devices) if d["max_output_channels"] > 0]
    if not outs:
        r.ng("出力デバイスがありません")
        return
    for i, d in outs:
        r.info(f"[{i}] {d['name']}（出力 {d['max_output_channels']}ch, {hostapis[d['hostapi']]['name']}）")
    target = next(((i, d) for i, d in outs if "kontrol s2 mk3" in d["name"].lower()), None)
    if target is None:
        r.info("S2 MK3 の音声出力は見つかりませんでした")
        return
    r.ok(f"S2 MK3 の音声出力があります（{target[1]['max_output_channels']}ch）")
    if not open_stream:
        return
    calls = []

    def silent(outdata, frames, time_info, status):  # noqa: ANN001
        outdata.fill(0)          # silence only - this check never makes a sound
        calls.append(frames)

    channels = min(4, target[1]["max_output_channels"])
    try:
        with sd.OutputStream(device=target[0], channels=channels, dtype="float32", callback=silent,
                             samplerate=target[1]["default_samplerate"]):
            time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        r.ng(f"S2 MK3 の音声出力を開けませんでした: {exc}")
        return
    if calls:
        r.ok(f"S2 MK3 の音声出力を無音で開けました（{channels}ch, {int(target[1]['default_samplerate'])} Hz）")
    else:
        r.ng("S2 MK3 の音声出力は開けましたが、データ要求が来ませんでした")


def check_app(r: Report, midi_ports: list[str], seconds: float, led: bool, interactive: bool):
    r.section("4. moum deck のコントローラー管理での認識")
    from moum_deck.audio.engine import Mixer
    from moum_deck.config import AppSettings
    from moum_deck.controllers.manager import ControllerManager

    manager = ControllerManager(mixer=Mixer(["1", "2", "3", "4"]), settings=AppSettings())
    try:
        _check_with_manager(r, manager, midi_ports, seconds, led, interactive)
    finally:
        manager.stop()       # always release the device, even after an error


def _check_with_manager(r: Report, manager, midi_ports: list[str], seconds: float, led: bool,
                        interactive: bool):
    from moum_deck.controllers.manager import S2MK3_CONTROLLER_ID

    manager.refresh_now()
    detected = manager.detected_devices()
    for cid, kind, label, enabled, in_use in detected:
        state = "使用中" if in_use else ("使う設定（未使用）" if enabled else "使わない（初期設定）")
        r.info(f"検出: {label}（{'HID' if kind != 'midi' else 'MIDI'}）→ {state}")
    for slot in ("slot1", "slot2"):
        cid = manager.controller_for_slot(slot)
        if cid:
            r.info(f"{'デッキ A・B' if slot == 'slot1' else 'デッキ C・D'} に割り当て: {manager.label_for_slot(slot)}")
    for cid, err in manager.open_errors.items():
        r.ng(f"{cid} を開けませんでした: {err}")
        r.warn("ほかの DJ アプリ（Traktor など）が起動していたら終了してから再実行してください")

    s2_used = S2MK3_CONTROLLER_ID in {c for c, *_ in manager.connected_controllers()}
    s2_midi = [p for p in midi_ports if "kontrol s2 mk3" in p.lower()]
    if s2_used and s2_midi:
        twice = [c for c, k, _l in manager.connected_controllers() if k == "midi" and c == f"midi:{s2_midi[0]}"]
        if twice:
            r.ng("S2 MK3 が HID と MIDI の両方でデッキに割り当てられています（二重割り当て）")
        else:
            r.ok("S2 MK3 は HID の1台として割り当て（MIDI ポート側は使わない設定で、二重割り当てなし）")

    if not s2_used:
        if S2MK3_CONTROLLER_ID in manager.open_errors:
            r.warn(input_monitoring_help())
        else:
            r.info("S2 MK3 はデッキに割り当てられていません（未接続なら正常）")
        return

    driver = manager.driver_for_controller(S2MK3_CONTROLLER_ID)
    r.ok("S2 MK3 を開きました")
    manager.start()      # LED refresh loop (and hotplug polling) as in the app
    start = driver.reports_received
    time.sleep(seconds)
    got = driver.reports_received - start
    latest = getattr(driver, "_latest_by_id", {})
    ids = ", ".join(f"0x{i:02x}" for i in sorted(latest)) or "なし"
    if driver.read_error:
        r.ng(f"読み取り中にエラー: {driver.read_error}")
        r.warn(input_monitoring_help())
    elif got > 0:
        r.ok(f"無操作のまま {seconds:g} 秒で入力レポートを {got} 件受信（レポート ID: {ids}）")
    else:
        r.info(f"無操作の {seconds:g} 秒間、入力レポートは来ませんでした（S2 MK3 は操作したときだけ送る仕組みとみられ、"
               "無操作なら正常。操作しての確認は --interactive）")
    # Ask the device for its current analog state directly (works without touching it):
    # proves two-way communication even when nothing was moved.
    try:
        analog = bytes(driver._device.get_input_report(0x02, 64))
    except Exception as exc:  # noqa: BLE001
        r.ng(f"現在のつまみ・フェーダー値を読み出せませんでした: {exc}")
        r.warn(input_monitoring_help())
    else:
        if analog[:1] == b"\x02" and len(analog) > 6:
            xf = int.from_bytes(analog[5:7], "little")
            r.ok(f"現在のつまみ・フェーダー値を読み出せました（{len(analog)} バイト、クロスフェーダー値 {xf}）")
        else:
            r.ng(f"読み出した値の形式が想定と違います: {analog[:8].hex()}")

    if led:
        writes_before = driver.led_write_failures
        manager.identify(S2MK3_CONTROLLER_ID, seconds=2.0)
        time.sleep(2.5)
        if driver.led_write_failures > writes_before:
            r.ng(f"LED への書き込みに失敗しました（{driver.led_write_failures - writes_before} 回）")
        else:
            r.ok("LED 点滅テストの書き込みに成功（本体の LED が2秒ほど点滅したはずです）")

    if interactive:
        r.section("5. 操作テスト（30 秒）: ボタン・つまみ・フェーダー・ジョグを触ってください")
        seen: dict[str, int] = {}
        end = time.monotonic() + 30
        while time.monotonic() < end:
            for target, count in list(driver.hits.items()):
                if seen.get(target) != count:
                    seen[target] = count
                    print(f"    反応: {target}")
            time.sleep(0.05)
        if seen:
            r.ok(f"{len(seen)} 種類の操作を認識しました")
        else:
            r.ng("操作を1つも認識しませんでした")
            r.warn(input_monitoring_help())


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--interactive", action="store_true")
    ap.add_argument("--no-led", action="store_true")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--data-dir", type=Path, default=None)
    args = ap.parse_args(argv)

    data_dir = args.data_dir or Path(tempfile.mkdtemp(prefix="moum_deck_check_"))
    os.environ["MOUM_DECK_APP_DATA_DIR"] = str(data_dir)   # never touch the real settings
    if str(SRC) not in sys.path:
        sys.path.insert(0, str(SRC))

    r = Report()
    print("moum deck コントローラー確認（macOS）")
    print(f"  macOS {platform.mac_ver()[0]} / {platform.machine()} / Python {platform.python_version()}")
    found = False
    try:
        s2_path = check_hid(r)
        ports = check_midi(r)
        found = s2_path is not None or any(h.lower() in p.lower() for p in ports for h in KNOWN_MIDI_HINTS)
        check_audio(r, open_stream=not args.no_audio)
        check_app(r, ports, args.seconds, led=not args.no_led, interactive=args.interactive)
    except Exception as exc:  # noqa: BLE001 - a check script must end with a readable verdict
        r.ng(f"確認中に予期しないエラー: {type(exc).__name__}: {exc}")
    print()
    if r.problems:
        print(f"結果: 問題 {r.problems} 件（上の [NG] を確認してください）")
        return 1
    if not found:
        print("結果: 対応コントローラー（S2 MK3 / DDJ-400 / DDJ-FLX4）が見つかりません。"
              "USB で接続して電源を入れてから、もう一度実行してください。")
        return 2
    print("結果: 問題なし")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

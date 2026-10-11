from moum_deck.library.usb import list_removable_volumes


def test_list_removable_volumes_runs_without_hardware():
    """No USB drive is expected to be attached in CI/dev; this only checks that
    enumeration itself never raises (T_ENVIRONMENT: must work with no hardware)."""
    volumes = list_removable_volumes()
    assert isinstance(volumes, list)

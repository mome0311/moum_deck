from moum_deck.ui.key_config import ALL_TARGETS, DEFAULT_BINDINGS, binding_description


def test_default_bindings_target_valid_decks_and_actions():
    for key, target in DEFAULT_BINDINGS.items():
        assert key
        assert target in ALL_TARGETS


def test_default_bindings_have_no_duplicate_keys():
    assert len(DEFAULT_BINDINGS) == len(set(DEFAULT_BINDINGS.keys()))


def test_binding_description_is_human_readable():
    assert binding_description("1:play_pause") == "Deck A: Play / Pause"
    assert binding_description("3:hotcue_2") == "Deck C: Hot Cue 2"


def test_all_targets_covers_every_deck_and_action():
    assert len(ALL_TARGETS) == 4 * 8  # 4 decks x 8 actions

import pytest
import desktop.editortabs as mod

CASES = [
    ("etb_dirty_compare", (1,)),
    ("etb_save_clear", (1,)),
    ("etb_instance_isolate", (1,)),
    ("etb_samefile_focus", (1,)),
    ("etb_close_confirm", (1,)),
    ("etb_draft_keep", (1,)),
    ("load_editortabs", (1,)),
    ("build_editortabs", (1,)),
    ("render_editortabs", (1,)),
    ("validate_editortabs", (1,)),
    ("metrics_editortabs", (1,)),
    ("audit_editortabs", (1,)),
    ("fallback_editortabs", (1,)),
    ("determinism_editortabs", (1,)),
    ("replay_editortabs", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None

"""Lightweight forwarding test for setup.sh.

setup.sh delegates the model controls to install.py. It must forward a single
coherent invocation so ``--model`` and ``--prefetch`` compose (finding #2):
not two separate install.py runs that would change the meaning of the flags.

We do not execute the real installer (it installs dependencies and downloads).
Instead we statically inspect the forwarding block, which is enough to catch a
regression back to split invocations.
"""

from pathlib import Path

SETUP = Path(__file__).resolve().parent.parent / "setup.sh"


def _forwarding_block() -> str:
    text = SETUP.read_text(encoding="utf-8")
    start = text.index('if [ -n "$SETUP_MODEL" ] || [ -n "$SETUP_PREFETCH" ]; then')
    end = text.index("# ── Done", start)
    return text[start:end]


def test_setup_sh_forwards_a_single_install_invocation():
    block = _forwarding_block()
    # Exactly one installation call in the forwarding block, not one per flag.
    assert block.count(".venv/bin/python install.py") == 1


def test_setup_sh_builds_both_flags_into_one_argument_array():
    block = _forwarding_block()
    # One INSTALL_ARGS array collects both --model and --prefetch, then a
    # single invocation uses it.
    assert "INSTALL_ARGS=()" in block
    assert 'INSTALL_ARGS+=("--model" "$SETUP_MODEL")' in block
    assert '"--prefetch"' in block
    assert '"--prefetch=$SETUP_PREFETCH"' in block
    assert '"${INSTALL_ARGS[@]}"' in block

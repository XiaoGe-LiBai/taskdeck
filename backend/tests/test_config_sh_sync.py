"""Unit & mock HTTP tests for QingLong config.sh export syncing."""
from __future__ import annotations

from app.services.qinglong_async import update_config_sh_export


def test_config_sh_add_missing_with_comment() -> None:
    src = 'export OTHER_VAR="abc"\n'
    out, changed = update_config_sh_export(
        src,
        "antacny_wxid",
        "pcmgr:624663846",
        action="add",
        comment="安踏抽金羊",
    )
    assert changed is True
    assert '# 安踏抽金羊' in out
    assert 'export antacny_wxid="pcmgr:624663846"' in out
    assert 'export OTHER_VAR="abc"' in out


def test_config_sh_append_and_dedup() -> None:
    src = (
        "# 安踏抽金羊\n"
        'export antacny_wxid="pcmgr:624663846@pcmgr:385344680"\n'
        'export OTHER="keep"\n'
    )
    out, changed = update_config_sh_export(
        src, "antacny_wxid", "pcmgr:624664359", action="add", comment="安踏抽金羊"
    )
    assert changed is True
    assert (
        'export antacny_wxid="pcmgr:624663846@pcmgr:385344680@pcmgr:624664359"' in out
    )
    assert 'export OTHER="keep"' in out

    # Duplicate ref should be a no-op
    out2, changed2 = update_config_sh_export(
        out, "antacny_wxid", "pcmgr:385344680", action="add"
    )
    assert changed2 is False
    assert out2 == out


def test_config_sh_remove_ref_and_empty() -> None:
    src = (
        "# 安踏抽金羊\n"
        'export antacny_wxid="pcmgr:111@pcmgr:222"\n'
        'export OTHER="keep"\n'
    )
    out, changed = update_config_sh_export(src, "antacny_wxid", "pcmgr:111", action="remove")
    assert changed is True
    assert 'export antacny_wxid="pcmgr:222"' in out
    assert 'export OTHER="keep"' in out

    out2, changed2 = update_config_sh_export(out, "antacny_wxid", "pcmgr:222", action="remove")
    assert changed2 is True
    assert 'export antacny_wxid=""' in out2

    # Removing absent ref is a no-op
    out3, changed3 = update_config_sh_export(out2, "antacny_wxid", "pcmgr:999", action="remove")
    assert changed3 is False
    assert out3 == out2

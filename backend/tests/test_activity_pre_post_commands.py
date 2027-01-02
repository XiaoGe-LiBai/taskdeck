"""Tests for per-activity pre/post run command isolation and placeholder rendering."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.services.qinglong_async import (
    build_inject_export_line,
    build_wrapped_cron_command,
    build_yyb_account_names_value,
    build_yyb_server_lines,
    derive_server_prefix,
    format_account_refs_value,
    mask_env_overrides_for_log,
    parse_task_env_overrides,
    render_command_placeholders,
    strip_wrapped_cron_command,
    update_config_sh_export,
    write_config_sh_export_exact,
)
from tests.conftest import login_admin


def test_render_command_placeholders_and_shell_wrapper() -> None:
    tpl = (
        "cp /ql/data/configs/{project_key}.sh /ql/data/config.sh\n"
        "sed -i 's#^YYB_SERVER=.*#YYB_SERVER=yyb-go:8000@{yyb_account_ref}#' /ql/data/config.sh\n"
        "# ep={endpoint_url} ql={ql_endpoint_id} var={env_name} raw=${FOO:-bar}"
    )
    rendered = render_command_placeholders(
        tpl,
        project_key="anta_cny",
        env_name="ANTACNY_WXID",
        yyb_account_ref="pcmgr:624663846",
        endpoint_url="http://192.168.1.10:5700",
        ql_endpoint_id=1,
    )
    assert "/ql/data/configs/anta_cny.sh" in rendered
    assert "YYB_SERVER=yyb-go:8000@pcmgr:624663846" in rendered
    assert "ql=1" in rendered
    assert "var=ANTACNY_WXID" in rendered
    assert "${FOO:-bar}" in rendered

    wrapped = build_wrapped_cron_command(
        "task scripts/anta.js",
        task_env_overrides="CUSTOM_API_KEY=pcmgr:624663846\n# comment\nYYB_SERVER=yyb-go:8000@pcmgr:624663846",
        pre_run_command="export EXTRA_VAR=1",
        post_run_command="echo post",
        pre_run_fail_abort=True,
    )
    assert "# taskdeck:isolated:start" in wrapped
    assert "export CUSTOM_API_KEY=pcmgr:624663846" in wrapped
    assert "if ! {" in wrapped
    assert "if ! (" not in wrapped
    assert "task scripts/anta.js" in wrapped
    assert "echo post" in wrapped
    assert 'exit "$__td_rc"' in wrapped

    masked = mask_env_overrides_for_log(parse_task_env_overrides("CUSTOM_API_KEY=pcmgr:624663846\nYYB_SERVER=yyb-go:8000"))
    assert masked["CUSTOM_API_KEY"] != "pcmgr:624663846"
    assert "***" in masked["CUSTOM_API_KEY"]
    assert masked["YYB_SERVER"] == "yyb-go:8000"

    # Idempotent re-wrap does not double-wrap
    rewrapped = build_wrapped_cron_command(
        wrapped,
        pre_run_command="echo pre2",
        post_run_command="echo post2",
        pre_run_fail_abort=False,
    )
    assert rewrapped.count("# taskdeck:isolated:start") == 1
    assert strip_wrapped_cron_command(rewrapped) == "task scripts/anta.js"
    assert "if ! {" not in rewrapped
    assert "echo pre2" in rewrapped
    assert "echo post2" in rewrapped


def test_config_sh_export_preserves_pcmgr_uid_aggregation() -> None:
    content, changed = update_config_sh_export("", "antacny_wxid", "pcmgr:624663846", action="add")
    assert changed is True
    assert 'export antacny_wxid="pcmgr:624663846"' in content

    content, changed = update_config_sh_export(content, "antacny_wxid", "pcmgr:385344680", action="add")
    assert changed is True
    assert 'export antacny_wxid="pcmgr:624663846@pcmgr:385344680"' in content

    # Duplicate ignored
    content2, changed = update_config_sh_export(content, "antacny_wxid", "pcmgr:624663846", action="add")
    assert changed is False
    assert content2 == content

    # Remove one preserves the other
    content, changed = update_config_sh_export(content, "antacny_wxid", "pcmgr:624663846", action="remove")
    assert changed is True
    assert 'export antacny_wxid="pcmgr:385344680"' in content


def test_yyb_server_lines_placeholder_and_dedup() -> None:
    prefix = derive_server_prefix("http://yyb-go:8000/")
    assert prefix == "yyb-go:8000"
    lines = build_yyb_server_lines(
        ["pcmgr:624663846", "pcmgr:385344680", "pcmgr:624663846"],
        prefix,
    )
    assert lines == "yyb-go:8000@pcmgr:624663846\nyyb-go:8000@pcmgr:385344680"

    rendered = render_command_placeholders(
        "export YYB_SERVER=$'{yyb_server_lines}'",
        yyb_server_lines=lines,
    )
    assert rendered == "export YYB_SERVER=$'yyb-go:8000@pcmgr:624663846\nyyb-go:8000@pcmgr:385344680'"


def test_format_account_refs_and_ansi_export() -> None:
    refs = ["pcmgr:624663846", "pcmgr:385344680", "pcmgr:624663846"]
    s_lines = format_account_refs_value(refs, fmt="server_lines", server_prefix="http://yyb-go:8000/")
    assert s_lines == "yyb-go:8000@pcmgr:624663846\nyyb-go:8000@pcmgr:385344680"
    assert build_inject_export_line("YYB_SERVER", s_lines) == (
        "export YYB_SERVER=$'yyb-go:8000@pcmgr:624663846\\nyyb-go:8000@pcmgr:385344680'"
    )
    at_val = format_account_refs_value(refs, fmt="at")
    assert at_val == "pcmgr:624663846@pcmgr:385344680"
    assert build_inject_export_line("antacny_wxid", at_val) == (
        'export antacny_wxid="pcmgr:624663846@pcmgr:385344680"'
    )
    assert build_inject_export_line("nfsqsxs_wxid", "pcmgr:385344680") == (
        'export nfsqsxs_wxid="pcmgr:385344680"'
    )
    assert format_account_refs_value(refs, fmt="comma") == "pcmgr:624663846,pcmgr:385344680"
    assert format_account_refs_value(refs, fmt="lines") == "pcmgr:624663846\npcmgr:385344680"


def test_write_config_sh_export_exact_multiline_and_clear() -> None:
    content, changed = write_config_sh_export_exact(
        "",
        "YYB_SERVER",
        "yyb-go:8000@pcmgr:625244697",
        comment="小米社区",
    )
    assert changed is True
    assert 'export YYB_SERVER="yyb-go:8000@pcmgr:625244697"' in content

    content, changed = write_config_sh_export_exact(
        content,
        "YYB_SERVER",
        "yyb-go:8000@pcmgr:625244697\nyyb-go:8000@pcmgr:624663846",
    )
    assert changed is True
    assert "export YYB_SERVER=$'yyb-go:8000@pcmgr:625244697\\nyyb-go:8000@pcmgr:624663846'" in content

    content, changed = write_config_sh_export_exact(content, "YYB_SERVER", "")
    assert changed is True
    assert "YYB_SERVER" not in content

    names_val = build_yyb_account_names_value(
        [
            ("pcmgr:624663846", "春茶与暮影"),
            ("pcmgr:385344680", '大号;="bad"$`'),
            ("pcmgr:624663846", "重复应忽略"),
        ]
    )
    assert names_val == "pcmgr:624663846=春茶与暮影;pcmgr:385344680=大号 bad"
    cfg, changed = write_config_sh_export_exact(
        'export antakidscny_wxid="pcmgr:624663846@pcmgr:385344680"\n',
        "YYB_ACCOUNT_NAMES",
        names_val,
        comment="TaskDeck 账号备注/昵称映射",
    )
    assert changed is True
    assert 'export antakidscny_wxid="pcmgr:624663846@pcmgr:385344680"' in cfg
    assert 'export YYB_ACCOUNT_NAMES="pcmgr:624663846=春茶与暮影;pcmgr:385344680=大号 bad"' in cfg


def test_admin_activity_pre_post_commands_crud(client: TestClient) -> None:
    login_admin(client)
    ql_ep = client.post(
        "/api/admin/endpoints",
        json={"kind": "qinglong", "name": "QL-ISO", "base_url": "http://127.0.0.1:5700"},
    )
    assert ql_ep.status_code in (200, 201), ql_ep.text
    ql_ep_id = ql_ep.json()["id"]

    yyb_ep = client.post(
        "/api/admin/endpoints",
        json={"kind": "yyb", "name": "YYB-ISO", "base_url": "http://127.0.0.1:8000"},
    )
    assert yyb_ep.status_code in (200, 201), yyb_ep.text
    yyb_ep_id = yyb_ep.json()["id"]

    # config mode ignores pre/post commands
    cfg_act = client.post(
        "/api/admin/activities",
        json={
            "project_key": "cfg_demo",
            "name": "Config模式",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb_ep_id,
            "ql_endpoint_id": ql_ep_id,
            "ql_sync_mode": "config",
            "env_name": "CFG_DEMO_WXID",
            "pre_run_command": "should be cleared",
            "post_run_command": "should be cleared",
        },
    )
    assert cfg_act.status_code == 201, cfg_act.text
    assert cfg_act.json()["pre_run_command"] is None
    assert cfg_act.json()["post_run_command"] is None

    # task mode persists pre/post commands and task command keyword
    created = client.post(
        "/api/admin/activities",
        json={
            "project_key": "iso_demo",
            "name": "Task模式活动",
            "channel": "yyb",
            "bind_type": "yyb_qr",
            "endpoint_id": yyb_ep_id,
            "ql_endpoint_id": ql_ep_id,
            "ql_sync_mode": "task",
            "env_name": "task lcmovie_YYB-GO-Script-i_main/wx-script/lxxf.py",
            "task_env_overrides": "CUSTOM_RUN_TAG={yyb_account_ref}",
            "pre_run_command": "echo pre {project_key}",
            "post_run_command": "echo post {yyb_account_ref}",
            "pre_run_fail_abort": True,
        },
    )
    assert created.status_code == 201, created.text
    data = created.json()
    assert data["ql_sync_mode"] == "task"
    assert data["task_env_overrides"] == "CUSTOM_RUN_TAG={yyb_account_ref}"
    assert data["pre_run_command"] == "echo pre {project_key}"
    assert data["post_run_command"] == "echo post {yyb_account_ref}"
    assert data["pre_run_fail_abort"] is True

    act_id = data["id"]
    # Exceeding 2000 chars rejected
    too_long = client.put(
        f"/api/admin/activities/{act_id}",
        json={"pre_run_command": "x" * 2001},
    )
    assert too_long.status_code == 422

    # Toggle abort flag and clear post command
    patched = client.put(
        f"/api/admin/activities/{act_id}",
        json={"post_run_command": "", "pre_run_fail_abort": False},
    )
    assert patched.status_code == 200, patched.text
    p_data = patched.json()
    assert p_data["post_run_command"] is None
    assert p_data["pre_run_fail_abort"] is False

    # Switching back to env clears task-only commands
    switched = client.put(
        f"/api/admin/activities/{act_id}",
        json={"ql_sync_mode": "env", "env_name": "ISO_DEMO_WXID"},
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["pre_run_command"] is None
    assert switched.json()["post_run_command"] is None

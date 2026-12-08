"""Headless Textual pilot tests for the PashasJobAgent TUI and CLI launcher."""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

import pytest
from textual.widgets import Button, ContentSwitcher, DataTable, Input, ListView, Select, Static, Switch
from typer.testing import CliRunner

from job_crawler.cli.app import (
    CLIContext,
    CLIServices,
    DeliverOptions,
    RunOptions,
    RunResult,
    create_app,
)
from job_crawler.cli.components import DoctorCheck
from job_crawler.config.defaults import default_sources_config, legacy_default_profile
from job_crawler.config.loader import load_profile, load_sources, save_profile, save_sources
from job_crawler.config.paths import resolve_paths
from job_crawler.delivery.splitter import build_delivery_record
from job_crawler.delivery.store import DeliveryStore
from job_crawler.models.delivery import DeliveryResult
from job_crawler.models.job import DigestArtifact, SelectedJob
from job_crawler.models.source import SourceAttempt
from job_crawler.tui.app import PashasJobAgentApp
from job_crawler.tui.backend import TUIBackend
from job_crawler.tui.theme import render_brand_logo


def _make_sample_run_result(dry_run: bool = False) -> RunResult:
    job = SelectedJob(
        title="Graduate Machine Learning Engineer",
        company="Fjord AI AS",
        location="Oslo, Norway",
        country="NO",
        url="https://finn.no/job/ad/479708992",
        source="finn",
        lane="ai_engineering",
        seniority="graduate",
        score=88,
        signals=("PyTorch", "Python", "time series"),
        deadline="2026-11-20",
        why="Strong PyTorch and time-series forecasting fit in Oslo.",
    )
    artifact = DigestArtifact(
        generated_at="2026-10-15T10:00:00+00:00",
        message="💼 JOB RADAR · 15 OCT\n1 fresh match\n\n🔗 https://finn.no/job/ad/479708992",
        selected_urls=(job.url,),
        selected_jobs=(job,),
        sources=(
            SourceAttempt(id="finn", country="NO", status="ok", fetched_count=12, new_count=1),
        ),
        warnings=(),
    )
    rec = build_delivery_record(
        artifact.message,
        delivery_id="deliv-001",
        channel="telegram",
        selected_urls=(job.url,),
    )
    return RunResult(
        artifact=artifact,
        dry_run=dry_run,
        delivery_result=None
        if dry_run
        else DeliveryResult(
            record=rec,
            delivered=True,
            sent_chunks=1,
            failed_chunks=0,
            total_chunks=1,
        ),
    )


def _setup_workspace(tmp_path: Path) -> tuple[TUIBackend, list[RunOptions], list[DeliverOptions]]:
    cfg_dir = tmp_path / "config"
    state_dir = tmp_path / "state"
    paths = resolve_paths(config_dir=cfg_dir, state_dir=state_dir, home=tmp_path)

    save_profile(legacy_default_profile(), paths.profile_path)
    save_sources(default_sources_config(), paths.sources_path)
    paths.last_digest_path.parent.mkdir(parents=True, exist_ok=True)
    paths.last_digest_path.write_text(
        "💼 JOB RADAR · 15 OCT\n🔗 https://finn.no/job/ad/479708992\n",
        encoding="utf-8",
    )

    store = DeliveryStore(paths.deliveries_path)
    rec = build_delivery_record(
        "💼 JOB RADAR · 15 OCT\n🔗 https://finn.no/job/ad/479708992",
        delivery_id="deliv-existing",
        channel="telegram",
        selected_urls=("https://finn.no/job/ad/479708992",),
    )
    store.upsert(rec)

    run_calls: list[RunOptions] = []
    deliver_calls: list[DeliverOptions] = []

    def fake_run(_ctx: CLIContext, opts: RunOptions) -> RunResult:
        run_calls.append(opts)
        return _make_sample_run_result(dry_run=opts.dry_run)

    def fake_deliver(_ctx: CLIContext, opts: DeliverOptions) -> list[DeliveryResult]:
        deliver_calls.append(opts)
        return [
            DeliveryResult(
                record=rec,
                delivered=True,
                sent_chunks=1,
                failed_chunks=0,
                total_chunks=1,
            )
        ]

    def fake_doctor_net(_ctx: CLIContext, _p: object, _s: object) -> list[DoctorCheck]:
        return [
            DoctorCheck("Network: FINN.no", "ok", "Job search reachable (HTTP 200)"),
            DoctorCheck("Network: LLM", "ok", "Reachable (HTTP 200)"),
        ]

    services = CLIServices(
        run_handler=fake_run,
        deliver_handler=fake_deliver,
        doctor_network_checker=fake_doctor_net,
    )
    backend = TUIBackend(
        paths=paths,
        services=services,
        env={"OPENAI_API_KEY": "sk-test-tui", "OPENAI_MODEL": "gpt-4o-mini"},
        home=tmp_path,
    )
    return backend, run_calls, deliver_calls


def test_brand_logo_responsive_tiers() -> None:
    wide = render_brand_logo(120).plain
    medium = render_brand_logo(65).plain
    compact = render_brand_logo(40).plain
    assert "█" in wide
    assert len(wide.splitlines()) == 5
    assert "█" in medium
    assert len(medium.splitlines()) > 5
    assert "PashasJobAgent" in compact


def test_tui_navigation_home_quick_bar_and_crawl_flow(tmp_path: Path) -> None:
    backend, run_calls, deliver_calls = _setup_workspace(tmp_path)

    async def _run() -> None:
        app = PashasJobAgentApp(backend=backend)
        async with app.run_test(size=(120, 38)) as pilot:
            # Starts on Home with search bar focused
            assert app.current_view == "home"
            switcher = app.query_one("#main-switcher", ContentSwitcher)
            assert switcher.current == "view-home"

            # Typing "finn" in Home quick bar filters Sources action
            search_input = app.query_one("#home-search-input", Input)
            search_input.value = "finn"
            await pilot.pause()
            results = app.query_one("#home-results-list", ListView)
            assert len(results.children) >= 1

            # Submitting executes top matching command -> jumps to Sources view
            await pilot.press("enter")
            await pilot.pause()
            assert app.current_view == "sources"
            assert switcher.current == "view-sources"

            # Toggle FINN queries & save sources.yaml right from the TUI
            app.query_one("#src-finn-queries", Input).value = "machine learning, pytorch"
            app.query_one("#btn-sources-save", Button).press()
            await pilot.pause()
            reloaded_sources = load_sources(backend.paths.sources_path)
            assert reloaded_sources.finn.enabled is True
            assert reloaded_sources.finn.queries == ("machine learning", "pytorch")

            # Launch a Dry Run crawl from Discover
            app.switch_view("discover")
            await pilot.pause()
            app.query_one("#btn-run-dry", Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert len(run_calls) == 1
            assert run_calls[0].dry_run is True
            discover_table = app.query_one("#discover-table", DataTable)
            assert discover_table.row_count == 1
            detail_text = str(app.query_one("#discover-detail", Static).render())
            assert "Graduate Machine Learning Engineer" in detail_text
            assert "https://finn.no/job/ad/479708992" in detail_text

            # Search the discovered job from the Home quick bar
            app.switch_view("home")
            await pilot.pause()
            app.query_one("#home-search-input", Input).value = "Fjord"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert app.current_view == "discover"

            # Edit Profile countries & save profile.yaml from the TUI
            app.switch_view("profile")
            await pilot.pause()
            app.query_one("#prof-primary-countries", Input).value = "NO, NL, CH"
            app.query_one("#btn-profile-save", Button).press()
            await pilot.pause()
            reloaded_profile = load_profile(backend.paths.profile_path)
            assert reloaded_profile.geography.primary_countries == ("NO", "NL", "CH")

            # Deliveries view retry
            app.switch_view("deliveries")
            await pilot.pause()
            assert app.query_one("#deliveries-table", DataTable).row_count == 1
            app.query_one("#btn-deliv-retry", Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert len(deliver_calls) == 1
            assert deliver_calls[0].retry is True

            # Doctor network checks + .env save (0o600 permissions)
            app.switch_view("doctor")
            await pilot.pause()
            app.query_one("#btn-doc-network", Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.query_one("#doctor-table", DataTable).row_count >= 2

            app.query_one("#env-openai-model", Input).value = "gpt-4.1-mini"
            app.query_one("#env-tg-chat", Input).value = "123456789"
            app.query_one("#btn-env-save", Button).press()
            await pilot.pause()
            env_file = backend.paths.config_env_path
            assert env_file.exists()
            mode = stat.S_IMODE(os.stat(env_file).st_mode)
            assert mode == 0o600
            env_content = env_file.read_text(encoding="utf-8")
            assert "OPENAI_MODEL=gpt-4.1-mini" in env_content
            assert "TELEGRAM_CHAT_ID=123456789" in env_content

            # Schedule generator (cron & launchd)
            app.switch_view("schedule")
            await pilot.pause()
            app.query_one("#btn-sched-launchd", Button).press()
            await pilot.pause()
            sched_txt = str(app.query_one("#sched-output", Static).render())
            assert "com.pashasjobagent.job-crawler" in sched_txt

    asyncio.run(_run())


def test_bare_cli_launches_tui_in_tty_and_prints_help_in_plain_mode(tmp_path: Path) -> None:
    runner = CliRunner()
    launched: list[Path] = []

    services = CLIServices(tui_handler=lambda ctx: launched.append(ctx.paths.config_dir))

    # Interactive TTY with no args -> launches TUI
    tty_app = create_app(services=services, env={}, home=tmp_path, is_tty=True)
    res_tty = runner.invoke(tty_app, [])
    assert res_tty.exit_code == 0, res_tty.output
    assert len(launched) == 1

    # Explicit `tui` subcommand also launches TUI
    res_cmd = runner.invoke(tty_app, ["tui"])
    assert res_cmd.exit_code == 0, res_cmd.output
    assert len(launched) == 2

    # Non-TTY / --plain with no args -> prints help instead of hanging on TUI
    plain_app = create_app(services=services, env={}, home=tmp_path, is_tty=False)
    res_plain = runner.invoke(plain_app, [])
    assert res_plain.exit_code == 0
    assert "Usage:" in res_plain.output
    assert len(launched) == 2


def test_tui_modals_and_keyboard_navigation(tmp_path: Path) -> None:
    backend, _run_calls, _deliver_calls = _setup_workspace(tmp_path)
    cv_file = tmp_path / "sample_cv.md"
    cv_file.write_text("# Pasha\nMSc AI & ML student. PyTorch, Python, time series.\n", encoding="utf-8")

    async def _run() -> None:
        app = PashasJobAgentApp(backend=backend)
        async with app.run_test(size=(120, 38)) as pilot:
            # Tab on empty Home search bar cycles smoothly to Discover
            await pilot.press("tab")
            await pilot.pause()
            assert app.current_view == "discover"

            # Number key 3 jumps to Sources, add a Greenhouse board via BoardModal
            await pilot.press("3")
            await pilot.pause()
            assert app.current_view == "sources"
            before_gh = app.query_one("#src-gh-table", DataTable).row_count
            app.query_one("#btn-gh-add", Button).press()
            await pilot.pause()
            app.screen.query_one("#board-slug", Input).value = "deepmindtest"
            app.screen.query_one("#board-company", Input).value = "DeepMind Test"
            app.screen.query_one("#board-country", Input).value = "UK"
            app.screen.query_one("#board-save", Button).press()
            await pilot.pause()
            assert app.query_one("#src-gh-table", DataTable).row_count == before_gh + 1

            # Number key 4 jumps to Profile, add a Track via TrackModal
            app.switch_view("profile")
            await pilot.pause()
            before_tracks = app.query_one("#prof-tracks-table", DataTable).row_count
            app.query_one("#btn-track-add", Button).press()
            await pilot.pause()
            app.screen.query_one("#track-name", Input).value = "Robotics ML"
            app.screen.query_one("#track-title-kw", Input).value = "robotics engineer, autonomy"
            app.screen.query_one("#track-queries", Input).value = "robotics ml intern"
            app.screen.query_one("#track-save", Button).press()
            await pilot.pause()
            assert app.query_one("#prof-tracks-table", DataTable).row_count == before_tracks + 1

            # Open CV Onboarding modal and preview privacy disclosure
            app.query_one("#btn-cv-onboarding", Button).press()
            await pilot.pause()
            app.screen.query_one("#cv-path", Input).value = str(cv_file)
            app.screen.query_one("#cv-preview", Button).press()
            await pilot.pause()
            disclosure_txt = str(app.screen.query_one("#cv-disclosure-box", Static).render())
            assert "sample_cv.md" in disclosure_txt
            assert app.screen.query_one("#cv-run", Button).disabled is False
            app.screen.query_one("#cv-cancel", Button).press()
            await pilot.pause()

            # Escape from subview returns to Home
            await pilot.press("escape")
            await pilot.pause()
            assert app.current_view == "home"

    asyncio.run(_run())


def test_tui_model_switcher_chinese_models_and_openrouter_key(tmp_path: Path) -> None:
    from job_crawler.cli.app import _redact_secrets
    from job_crawler.config.secrets import OPENROUTER_BASE_URL, load_secrets
    from job_crawler.llm import OpenAICompatClient

    backend, _run_calls, _deliver_calls = _setup_workspace(tmp_path)

    async def _run() -> None:
        app = PashasJobAgentApp(backend=backend)
        async with app.run_test(size=(120, 38)) as pilot:
            # Typing "deepseek" in Home quick bar surfaces the Model Switcher
            app.query_one("#home-search-input", Input).value = "deepseek"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()

            # ModelPickerModal is now open; filter to Chinese models and pick DeepSeek V4.1 Flash
            app.screen.query_one("#model-filter", Input).value = "china"
            await pilot.pause()
            table = app.screen.query_one("#model-picker-table", DataTable)
            assert table.row_count >= 10  # DeepSeek V4.1/V4/V3.2, Qwen4, Kimi K3.1/K3, GLM-5.4/5.3, MiniMax M4

            app.screen.query_one("#model-custom-id", Input).value = "deepseek/deepseek-v4.1-flash"
            app.screen.query_one("#model-openrouter-key", Input).value = "sk-or-v1-secret-test-123"
            app.screen.query_one("#model-save", Button).press()
            await pilot.pause()

            # Home meta bar reflects active Chinese model + OpenRouter provider
            meta_txt = str(app.query_one("#home-meta-bar", Static).render())
            assert "deepseek/deepseek-v4.1-flash" in meta_txt
            assert "OpenRouter" in meta_txt

            # Persisted in .env with 0o600 permissions
            env_file = backend.paths.config_env_path
            assert stat.S_IMODE(os.stat(env_file).st_mode) == 0o600
            loaded = load_secrets(paths=backend.paths, env={}, home=tmp_path)
            assert loaded.openai_model == "deepseek/deepseek-v4.1-flash"
            assert loaded.uses_openrouter is True
            assert loaded.effective_llm_base_url() == OPENROUTER_BASE_URL
            assert loaded.effective_llm_api_key() == "sk-or-v1-secret-test-123"
            assert "sk-or-v1-secret-test-123" not in _redact_secrets(
                "leak sk-or-v1-secret-test-123 here", loaded
            )

            # OpenAICompatClient.from_secrets routes cleanly to OpenRouter with the OpenRouter key
            client = OpenAICompatClient.from_secrets(loaded)
            try:
                assert client.model == "deepseek/deepseek-v4.1-flash"
                assert "openrouter.ai" in client.base_url
            finally:
                client.close()

            # Doctor & Settings shows OpenRouter key configured without leaking raw secret
            app.switch_view("doctor")
            await pilot.pause()
            or_input = app.query_one("#env-openrouter-key", Input)
            assert or_input.value == ""
            assert "Configured" in or_input.placeholder

            # Switch to Qwen 4 Max via `m` hotkey (when not typing in an input)
            app.query_one("#doctor-table", DataTable).focus()
            await pilot.press("m")
            await pilot.pause()
            app.screen.query_one("#model-custom-id", Input).value = "qwen/qwen4-max"
            app.screen.query_one("#model-save", Button).press()
            await pilot.pause()
            assert app.snapshot.secrets.openai_model == "qwen/qwen4-max"
            assert app.snapshot.secrets.uses_openrouter is True

            # Switch back to direct OpenAI model -> clears OpenRouter base URL
            app.action_open_model_picker()
            await pilot.pause()
            app.screen.query_one("#model-custom-id", Input).value = "gpt-4.1-mini"
            app.screen.query_one("#model-provider", Select).value = "openai"
            app.screen.query_one("#model-save", Button).press()
            await pilot.pause()
            reloaded_openai = load_secrets(paths=backend.paths, env={}, home=tmp_path)
            assert reloaded_openai.openai_model == "gpt-4.1-mini"
            assert reloaded_openai.openai_base_url is None
            assert reloaded_openai.uses_openrouter is False

    asyncio.run(_run())


def test_fetch_openrouter_models_merges_live_catalog_and_excludes_batch_tee(tmp_path: Path) -> None:
    import httpx

    backend, _run_calls, _deliver_calls = _setup_workspace(tmp_path)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "qwen/qwen4-max", "name": "Qwen 4 Max", "context_length": 256000},
                    {"id": "qwen/qwen4-next-custom", "name": "Qwen 4 Next", "context_length": 131072},
                    {"id": "deepseek/deepseek-v4.1-flash:batch", "name": "Ignore Batch"},
                    {"id": "qwen/qwen4-35b-a3b:tee", "name": "Ignore TEE"},
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        merged = backend.fetch_openrouter_models(client=client)

    ids = [m.model_id for m in merged]
    assert "deepseek/deepseek-v4.1-flash" in ids
    assert "qwen/qwen4-max" in ids
    assert "qwen/qwen4-next-custom" in ids
    assert "deepseek/deepseek-v4.1-flash:batch" not in ids
    assert "qwen/qwen4-35b-a3b:tee" not in ids
    by_id = {m.model_id: m for m in merged}
    assert by_id["qwen/qwen4-next-custom"].origin == "China"
    assert "131k ctx" in by_id["qwen/qwen4-next-custom"].notes


def test_tui_worker_errors_stay_inline_without_crashing(tmp_path: Path) -> None:
    backend, _run_calls, _deliver_calls = _setup_workspace(tmp_path)
    cv_file = tmp_path / "cv.md"
    cv_file.write_text("# Candidate\nPython PyTorch ML\n", encoding="utf-8")

    def boom_init(_ctx: CLIContext, _opts: object) -> object:
        raise RuntimeError("model not found 404")

    backend.services = CLIServices(
        init_handler=boom_init,  # type: ignore[arg-type]
        run_handler=backend.services.run_handler,
        deliver_handler=backend.services.deliver_handler,
        doctor_network_checker=backend.services.doctor_network_checker,
    )

    async def _run() -> None:
        app = PashasJobAgentApp(backend=backend)
        async with app.run_test(size=(120, 38)) as pilot:
            app.action_open_cv_onboarding()
            await pilot.pause()
            app.screen.query_one("#cv-path", Input).value = str(cv_file)
            app.screen.query_one("#cv-preview", Button).press()
            await pilot.pause()
            app.screen.query_one("#cv-run", Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            # App must stay alive and show the error inline inside the modal
            status_txt = str(app.screen.query_one("#cv-status", Static).render())
            assert "model not found 404" in status_txt
            assert app.screen.query_one("#cv-run", Button).disabled is False

    asyncio.run(_run())


def test_tui_telegram_guided_setup_detect_and_test(tmp_path: Path) -> None:
    import httpx
    from job_crawler.config.secrets import load_secrets

    backend, _run_calls, _deliver_calls = _setup_workspace(tmp_path)
    sent_payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getMe"):
            return httpx.Response(200, json={"ok": True, "result": {"username": "pashas_job_bot"}})
        if request.url.path.endswith("/getUpdates"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {
                            "update_id": 1,
                            "message": {
                                "chat": {"id": 987654321, "first_name": "Pasha"},
                                "text": "/start",
                            },
                        }
                    ],
                },
            )
        if request.url.path.endswith("/sendMessage"):
            import json as _json

            sent_payloads.append(_json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})
        return httpx.Response(404)

    # Test backend helpers directly with mocked HTTP transport (zero live calls)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        bot_user, chat_id, msg = backend.detect_telegram_chat("123456:SECRET_TOK", client=client)
        assert bot_user == "pashas_job_bot"
        assert chat_id == "987654321"
        assert "@pashas_job_bot" in msg

        ping_msg = backend.send_telegram_test_message(
            bot_token="123456:SECRET_TOK",
            chat_id=chat_id,
            client=client,
        )
        assert "987654321" in ping_msg
        assert sent_payloads[0]["chat_id"] == "987654321"

    # Error path must never leak bot token
    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

    with httpx.Client(transport=httpx.MockTransport(fail_handler)) as client:
        with pytest.raises(RuntimeError) as exc_info:
            backend.detect_telegram_chat("999999:NEVER_LEAK_THIS", client=client)
        assert "NEVER_LEAK_THIS" not in str(exc_info.value)

    # Test TelegramSetupModal UI flow in Textual pilot (monkeypatching backend methods)
    backend.detect_telegram_chat = lambda _tok=None, **_kw: (  # type: ignore[method-assign]
        "pashas_job_bot",
        "987654321",
        "Connected to @pashas_job_bot — detected Chat ID 987654321 (Pasha).",
    )
    backend.send_telegram_test_message = lambda **_kw: "Test message sent to Chat ID 987654321!"  # type: ignore[method-assign]

    async def _run() -> None:
        app = PashasJobAgentApp(backend=backend)
        async with app.run_test(size=(120, 38)) as pilot:
            # Typing "telegram" in Home quick bar opens TelegramSetupModal
            app.query_one("#home-search-input", Input).value = "telegram"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()

            guide_txt = str(app.screen.query_one("#tg-guide", Static).render())
            assert "@BotFather" in guide_txt
            assert "/newbot" in guide_txt
            assert "/start" in guide_txt

            app.screen.query_one("#tg-bot-token", Input).value = "123456:TEST_BOT_TOKEN"
            app.screen.query_one("#tg-detect", Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.screen.query_one("#tg-chat-id", Input).value == "987654321"

            app.screen.query_one("#tg-save-test", Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()

            loaded = load_secrets(paths=backend.paths, env={}, home=tmp_path)
            assert loaded.get_telegram_bot_token() == "123456:TEST_BOT_TOKEN"
            assert loaded.telegram_chat_id == "987654321"
            assert loaded.has_telegram is True
            assert stat.S_IMODE(os.stat(backend.paths.config_env_path).st_mode) == 0o600

    asyncio.run(_run())

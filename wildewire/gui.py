"""pywebview desktop GUI and Python JS bridge for WildeWire."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from wildewire import __version__
from wildewire.cli import SnipeSummary, run_snipe
from wildewire.config import WildeWireSettings
from wildewire.exporters import (
    BriefData,
    build_image_data_uri,
    export_csv,
    export_html,
    export_markdown,
    partition_classified_rows,
    partition_fallback_queries,
)
from wildewire.llm import LlamaServerClient
from wildewire.paths import get_default_gui_db_path, get_ui_dir
from wildewire.storage.db import RadarDB

_SLUG_RE = re.compile(r"[^a-z0-9]+")
DEFAULT_GUI_LLM_URL = "http://127.0.0.1:5555/v1"
_CLI_DEFAULT_LLM_URL = "http://127.0.0.1:8080/v1"


def get_gui_config_path(db_path: Path) -> Path:
    """Return the local JSON config path stored alongside radar.db."""
    return db_path.parent / "wildewire_config.json"


def normalize_endpoint_url(url: str) -> str:
    """Validate and normalize a local OpenAI-compatible endpoint URL."""
    cleaned = url.strip().rstrip("/")
    if not cleaned or not (
        cleaned.startswith("http://") or cleaned.startswith("https://")
    ):
        raise ValueError("Endpoint URL must start with http:// or https://")
    return cleaned


def load_local_ai_config(db_path: Path) -> dict[str, Any]:
    """Load persisted GUI AI settings from alongside radar.db if present."""
    cfg_path = get_gui_config_path(db_path)
    if not cfg_path.is_file():
        return {}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}

    raw_url = raw.get("llm_base_url")
    cleaned_url = ""
    if isinstance(raw_url, str) and raw_url.strip():
        try:
            cleaned_url = normalize_endpoint_url(raw_url)
        except ValueError:
            cleaned_url = ""

    raw_enabled = raw.get("ai_enabled")
    if isinstance(raw_enabled, bool):
        ai_enabled = raw_enabled and bool(cleaned_url)
    else:
        ai_enabled = bool(cleaned_url)

    return {"llm_base_url": cleaned_url, "ai_enabled": ai_enabled}


def save_local_ai_config(
    db_path: Path,
    llm_base_url: str,
    *,
    ai_enabled: bool = True,
) -> Path:
    """Persist the custom local AI endpoint URL and enabled flag next to radar.db."""
    cleaned = normalize_endpoint_url(llm_base_url) if (ai_enabled and llm_base_url.strip()) else ""
    cfg_path = get_gui_config_path(db_path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                payload.update(existing)
        except (OSError, ValueError):
            pass
    payload["llm_base_url"] = cleaned
    payload["ai_enabled"] = bool(ai_enabled and cleaned)
    cfg_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return cfg_path


async def _default_health_check(settings: WildeWireSettings) -> bool:
    try:
        async with LlamaServerClient(settings) as llm:
            return await llm.health_check()
    except Exception:
        return False


async def build_brief_data(
    seed: str,
    *,
    settings: WildeWireSettings,
    summary: SnipeSummary,
    limit: int = 100,
) -> BriefData:
    """Hydrate structured BriefData from radar.db for GUI preview and exporters."""
    async with RadarDB(settings.db_path) as db:
        classified = await db.list_classified_brief_rows(
            seed_filter=seed,
            limit=limit,
        )
        fallback = (
            []
            if classified
            else await db.list_seed_canonical_queries(
                seed_filter=seed,
                limit=limit,
            )
        )

    return BriefData(
        seed=seed,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        llm_used=summary.llm_used,
        note=None,
        collector_hits=dict(summary.scan.engine_hits),
        classified_rows=classified,
        fallback_queries=fallback,
        markdown=summary.markdown,
    )


def _brief_to_ui_payload(brief: BriefData, summary: SnipeSummary) -> dict[str, Any]:
    base: dict[str, Any] = {
        "seed": brief.seed,
        "generated_at": brief.generated_at,
        "llm_used": brief.llm_used,
        "note": brief.note,
        "collector_hits": brief.collector_hits,
        "markdown": brief.markdown,
        "queries_persisted": summary.scan.queries_persisted,
        "merged_count": summary.dedup.merged,
    }
    if brief.classified_rows:
        top_angles, commodity_rows, off_topic_rows = partition_classified_rows(
            brief.classified_rows, brief.seed
        )
        base.update(
            {
                "mode": "classified",
                "top_angles": top_angles,
                "commodity_rows": commodity_rows,
                "off_topic_rows": off_topic_rows,
            }
        )
    else:
        on_topic, off_topic = partition_fallback_queries(
            brief.fallback_queries, brief.seed
        )
        base.update(
            {
                "mode": "tier0",
                "tier0_on_topic": [q.model_dump(mode="json") for q in on_topic],
                "tier0_off_topic": [q.model_dump(mode="json") for q in off_topic],
            }
        )
    return base


class WildeWireGuiApi:
    """Thread-safe Python API exposed to pywebview via window.pywebview.api."""

    def __init__(
        self,
        settings: WildeWireSettings | None = None,
        *,
        snipe_fn: Callable[..., Any] | None = None,
        health_check_fn: Callable[[WildeWireSettings], Any] | None = None,
        save_dialog_fn: Callable[[str, tuple[str, ...]], Any] | None = None,
        eval_js_fn: Callable[[str, Any], None] | None = None,
    ) -> None:
        base_settings = settings or WildeWireSettings(
            db_path=get_default_gui_db_path()
        )
        saved_cfg = load_local_ai_config(base_settings.db_path)
        if saved_cfg:
            self.ai_enabled = bool(saved_cfg.get("ai_enabled", False))
            self.ai_endpoint_url = str(saved_cfg.get("llm_base_url") or "")
            if self.ai_endpoint_url:
                base_settings = base_settings.model_copy(
                    update={"llm_base_url": self.ai_endpoint_url}
                )
        else:
            if base_settings.llm_base_url == _CLI_DEFAULT_LLM_URL:
                base_settings = base_settings.model_copy(
                    update={"llm_base_url": DEFAULT_GUI_LLM_URL}
                )
            self.ai_endpoint_url = base_settings.llm_base_url
            self.ai_enabled = bool(self.ai_endpoint_url)
        self.settings = base_settings
        self._snipe_fn = snipe_fn or run_snipe
        self._health_check_fn = health_check_fn or _default_health_check
        self._save_dialog_fn = save_dialog_fn
        self._eval_js_fn = eval_js_fn
        self._window: Any = None
        self._run_lock = threading.Lock()
        self._is_running = False
        self._active_thread: threading.Thread | None = None
        self.last_brief: BriefData | None = None
        self._header_uri = build_image_data_uri(
            "wildewire_app_header.png", max_width=760
        )

    def attach_window(self, window: Any) -> None:
        """Bind the active pywebview Window for JS callbacks and file dialogs."""
        self._window = window

    def _eval_js(self, fn_name: str, payload: Any) -> None:
        if self._eval_js_fn is not None:
            self._eval_js_fn(fn_name, payload)
            return
        if self._window is not None:
            script = f"{fn_name}({json.dumps(payload)})"
            self._window.evaluate_js(script)

    def check_llm_status(self) -> dict[str, Any]:
        """Probe local AI health when enabled and configured, without crashing."""
        if not self.ai_enabled or not self.ai_endpoint_url:
            return {
                "online": False,
                "enabled": False,
                "configured": False,
                "label": "Live Search",
            }

        online = False
        try:
            online = bool(asyncio.run(self._health_check_fn(self.settings)))
        except Exception:
            online = False

        label = "Live Search + AI" if online else "Live Search"
        return {
            "online": online,
            "enabled": True,
            "configured": True,
            "label": label,
        }

    def get_initial_state(self) -> dict[str, Any]:
        """Return initial branding assets and launch background LLM status probe."""
        def _probe_and_push() -> None:
            status = self.check_llm_status()
            self._eval_js("window.__wildewireOnLlmStatus", status)

        threading.Thread(target=_probe_and_push, daemon=True).start()
        return {
            "version": __version__,
            "db_path": str(self.settings.db_path),
            "header_uri": self._header_uri,
            "llm_base_url": self.ai_endpoint_url,
            "ai_enabled": self.ai_enabled,
        }

    def test_ai_connection(self, endpoint_url: str) -> dict[str, Any]:
        """Ping an OpenAI-compatible local AI endpoint and sync header light if active."""
        try:
            cleaned = normalize_endpoint_url(endpoint_url)
        except ValueError as exc:
            return {"ok": False, "online": False, "error": str(exc)}

        probe_settings = self.settings.model_copy(update={"llm_base_url": cleaned})
        online = False
        try:
            online = bool(asyncio.run(self._health_check_fn(probe_settings)))
        except Exception:
            online = False

        # Reflect actual live availability immediately if testing the currently configured URL
        if self.ai_enabled and cleaned == self.ai_endpoint_url:
            self._eval_js(
                "window.__wildewireOnLlmStatus",
                {
                    "online": online,
                    "enabled": True,
                    "configured": True,
                    "label": "Live Search + AI" if online else "Live Search",
                },
            )

        return {
            "ok": True,
            "online": online,
            "url": cleaned,
            "message": (
                f"Connected: Local AI server is online at {cleaned}"
                if online
                else f"Offline: No local AI server responded at {cleaned}"
            ),
        }

    def clear_ai_settings(self) -> dict[str, Any]:
        """Clear and disable the saved local AI endpoint without requiring a restart."""
        cfg_path = save_local_ai_config(
            self.settings.db_path, "", ai_enabled=False
        )
        self.ai_enabled = False
        self.ai_endpoint_url = ""
        status = {
            "online": False,
            "enabled": False,
            "configured": False,
            "label": "Live Search",
        }
        self._eval_js("window.__wildewireOnLlmStatus", status)
        return {
            "cleared": True,
            "enabled": False,
            "online": False,
            "llm_base_url": "",
            "config_path": str(cfg_path),
            "label": "Live Search",
        }

    def save_ai_settings(self, endpoint_url: str) -> dict[str, Any]:
        """Persist the chosen AI endpoint URL next to radar.db and refresh header status."""
        if not endpoint_url.strip():
            cleared = self.clear_ai_settings()
            cleared["saved"] = True
            return cleared

        try:
            cleaned = normalize_endpoint_url(endpoint_url)
        except ValueError as exc:
            return {"saved": False, "error": str(exc)}

        cfg_path = save_local_ai_config(
            self.settings.db_path, cleaned, ai_enabled=True
        )
        self.ai_enabled = True
        self.ai_endpoint_url = cleaned
        self.settings = self.settings.model_copy(update={"llm_base_url": cleaned})
        status = self.check_llm_status()
        self._eval_js("window.__wildewireOnLlmStatus", status)
        return {
            "saved": True,
            "enabled": True,
            "llm_base_url": cleaned,
            "config_path": str(cfg_path),
            "online": status["online"],
            "label": status["label"],
        }

    def start_snipe(
        self,
        seed: str,
        no_llm: bool = False,
        fast_mode: bool = False,
    ) -> dict[str, Any]:
        """Run the full snipe pipeline on a background thread without blocking the UI."""
        clean_seed = " ".join(seed.split())
        if not clean_seed:
            return {"started": False, "error": "Please enter a non-empty seed topic."}

        with self._run_lock:
            if self._is_running:
                return {"started": False, "error": "A snipe scan is already running."}
            self._is_running = True

        effective_no_llm = bool(
            no_llm or not self.ai_enabled or not self.ai_endpoint_url
        )

        def _worker() -> None:
            try:
                async def _exec() -> tuple[SnipeSummary, BriefData]:
                    summary = await self._snipe_fn(
                        clean_seed,
                        settings=self.settings,
                        no_llm=effective_no_llm,
                        expand_alphabet=not fast_mode,
                        expand_editorial=True,
                        on_progress=lambda msg: self._eval_js(
                            "window.__wildewireOnProgress", msg
                        ),
                    )
                    brief = await build_brief_data(
                        clean_seed,
                        settings=self.settings,
                        summary=summary,
                    )
                    return summary, brief

                summary, brief = asyncio.run(_exec())
                self.last_brief = brief
                payload = _brief_to_ui_payload(brief, summary)
                self._eval_js("window.__wildewireOnComplete", payload)
            except Exception as exc:
                self._eval_js("window.__wildewireOnError", str(exc))
            finally:
                with self._run_lock:
                    self._is_running = False

        thread = threading.Thread(target=_worker, daemon=True)
        self._active_thread = thread
        thread.start()
        return {"started": True, "seed": clean_seed}

    def wait_for_idle(self, timeout: float = 10.0) -> None:
        """Wait for the active background snipe thread to finish (used in tests)."""
        thread = self._active_thread
        if thread is not None:
            thread.join(timeout=timeout)

    def _open_save_dialog(
        self, default_filename: str, file_types: tuple[str, ...]
    ) -> Path | None:
        if self._save_dialog_fn is not None:
            selected = self._save_dialog_fn(default_filename, file_types)
        else:
            if self._window is None:
                raise RuntimeError("GUI window is not attached for native save dialog.")
            import webview

            save_const = getattr(getattr(webview, "FileDialog", None), "SAVE", None)
            if save_const is None:
                save_const = webview.SAVE_DIALOG
            selected = self._window.create_file_dialog(
                save_const,
                save_filename=default_filename,
                file_types=file_types,
            )

        if not selected:
            return None
        if isinstance(selected, (list, tuple)):
            if not selected:
                return None
            return Path(str(selected[0]))
        return Path(str(selected))

    def export_brief(self, fmt: str = "html") -> dict[str, Any]:
        """Export the most recent brief via native Save dialog in HTML, MD, or CSV."""
        if self.last_brief is None:
            return {"saved": False, "error": "Run a Snipe scan before exporting."}

        normalized_fmt = fmt.strip().lower()
        if normalized_fmt not in ("html", "md", "csv"):
            return {"saved": False, "error": f"Unsupported export format: {fmt!r}"}

        slug = _SLUG_RE.sub("_", self.last_brief.seed.lower()).strip("_") or "brief"
        date_tag = datetime.now(timezone.utc).strftime("%Y%m%d")
        default_filename = f"wildewire_{slug}_{date_tag}.{normalized_fmt}"

        filter_map = {
            "html": ("Styled HTML (*.html)", "All files (*.*)"),
            "md": ("Markdown (*.md)", "All files (*.*)"),
            "csv": ("CSV (*.csv)", "All files (*.*)"),
        }
        dest = self._open_save_dialog(default_filename, filter_map[normalized_fmt])
        if dest is None:
            return {"saved": False, "cancelled": True}

        if not dest.suffix:
            dest = dest.with_suffix(f".{normalized_fmt}")
        dest.parent.mkdir(parents=True, exist_ok=True)

        if normalized_fmt == "html":
            content = export_html(
                self.last_brief,
                header_data_uri=self._header_uri,
            )
        elif normalized_fmt == "md":
            content = export_markdown(self.last_brief)
        else:
            content = export_csv(self.last_brief)

        dest.write_text(content, encoding="utf-8")
        return {"saved": True, "path": str(dest), "format": normalized_fmt}


def main() -> None:
    """Launch the standalone pywebview WildeWire desktop window."""
    import webview

    settings = WildeWireSettings(db_path=get_default_gui_db_path())
    api = WildeWireGuiApi(settings)
    ui_index = get_ui_dir() / "index.html"

    window = webview.create_window(
        "WildeWire",
        url=str(ui_index),
        js_api=api,
        width=1180,
        height=840,
        min_size=(900, 640),
        background_color="#09090D",
        text_select=True,
    )
    api.attach_window(window)
    webview.start(http_server=True)


if __name__ == "__main__":
    main()

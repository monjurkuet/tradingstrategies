from __future__ import annotations

import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from config import format_redacted_config, load_config


BASE_CONFIG = textwrap.dedent(
    """
    api:
      youtube_base_url: "https://youtube.example/api/v1"
    llm:
      base_url: "https://llm.example/v1"
      model: "yaml-model"
      max_tokens: 4096
      temperature: 0.1
      request_timeout: 120
    extraction:
      strategy: "single_call_first"
      single_call_max_chars: 500000
      chunk_size_chars: 12000
      chunk_overlap_chars: 500
      min_confidence: 2
      require_entry: true
      require_condition: true
      max_setups_per_video: 20
    quality:
      max_zone_width_pct: 0.35
      max_level_ratio: 8.0
      dedup_entry_tolerance_pct: 0.01
      dedup_condition_token_overlap: 0.6
    channels:
      - channel_id: "abc123"
        handle: "Demo"
        title: "Demo Channel"
    fetch:
      videos_per_channel: 10
    storage:
      mongodb_url: "mongodb://yaml-default:27017"
      database: "yaml_db"
      collection: "yaml_collection"
      setup_expiry_days: 30
    output:
      export_json: true
      export_path: "./output/trade_setups.json"
      log_level: "INFO"
    review:
      enabled: true
    """
)


class ConfigTests(unittest.TestCase):
    def _write_files(self, env_text: str = "") -> Path:
        tempdir = Path(tempfile.mkdtemp())
        (tempdir / "pipeline.yaml").write_text(BASE_CONFIG)
        (tempdir / ".env").write_text(env_text)
        return tempdir

    def test_env_overrides_yaml(self) -> None:
        tempdir = self._write_files(
            "YT_PIPELINE_API=yt-file-key\n"
            "MONGODB_URL=mongodb://env-file:27017\n"
            "OPENAI_API_KEY=file-openai-key\n"
        )

        with patch.dict(
            os.environ,
            {
                "LLM_MODEL": "shell-model",
                "MONGODB_DATABASE": "shell_db",
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ.get("HOME", ""),
            },
            clear=True,
        ):
            config = load_config(tempdir / "pipeline.yaml")

        self.assertEqual(config["api"]["api_key"], "yt-file-key")
        self.assertEqual(config["storage"]["mongodb_url"], "mongodb://env-file:27017")
        self.assertEqual(config["storage"]["database"], "shell_db")
        self.assertEqual(config["llm"]["model"], "shell-model")
        self.assertEqual(config["llm"]["api_key"], "file-openai-key")
        self.assertEqual(config["llm"]["extractor"]["model"], "shell-model")
        self.assertEqual(config["llm"]["judge"]["model"], "shell-model")
        self.assertEqual(config["api"]["youtube_base_url"], "https://youtube.example")
        self.assertEqual(config["llm"]["base_url"], "https://llm.example")

    def test_openai_api_ley_fallback_logs_warning(self) -> None:
        tempdir = self._write_files(
            "YT_PIPELINE_API=yt-file-key\nOPENAI_API_LEY=legacy-openai-key\n"
        )

        with self.assertLogs("config", level="WARNING") as logs:
            config = load_config(tempdir / "pipeline.yaml")

        self.assertEqual(config["llm"]["api_key"], "legacy-openai-key")
        self.assertIn("OPENAI_API_LEY is deprecated", "\n".join(logs.output))

    def test_youtube_api_key_alias_takes_precedence(self) -> None:
        tempdir = self._write_files(
            "YT_PIPELINE_API=legacy-key\nYT_PIPELINE_API_KEY=preferred-key\n"
        )

        config = load_config(tempdir / "pipeline.yaml")

        self.assertEqual(config["api"]["api_key"], "preferred-key")

    def test_role_specific_llm_env_overrides_take_precedence(self) -> None:
        tempdir = self._write_files(
            "YT_PIPELINE_API=yt-file-key\nOPENAI_API_KEY=shared-openai-key\n"
        )

        with patch.dict(
            os.environ,
            {
                "LLM_JUDGE_BASE_URL": "https://judge.example/v1",
                "LLM_JUDGE_MODEL": "judge-model",
                "LLM_JUDGE_API_KEY": "judge-secret",
                "LLM_REFINER_MODEL": "refiner-model",
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ.get("HOME", ""),
            },
            clear=True,
        ):
            config = load_config(tempdir / "pipeline.yaml")

        self.assertEqual(config["llm"]["extractor"]["api_key"], "shared-openai-key")
        self.assertEqual(config["llm"]["judge"]["base_url"], "https://judge.example")
        self.assertEqual(config["llm"]["judge"]["model"], "judge-model")
        self.assertEqual(config["llm"]["judge"]["api_key"], "judge-secret")
        self.assertEqual(config["llm"]["refiner"]["model"], "refiner-model")
        self.assertEqual(config["llm"]["arbiter"]["model"], "yaml-model")

    def test_redacted_config_never_prints_secret_values(self) -> None:
        tempdir = self._write_files(
            "YT_PIPELINE_API_KEY=top-secret-youtube\n"
            "OPENAI_API_KEY=top-secret-openai\n"
            "MONGODB_URL=mongodb+srv://user:password@example.mongodb.net/\n"
        )

        config = load_config(tempdir / "pipeline.yaml")
        rendered = format_redacted_config(config)

        self.assertIn("<set>", rendered)
        self.assertIn('"extractor"', rendered)
        self.assertNotIn("top-secret-youtube", rendered)
        self.assertNotIn("top-secret-openai", rendered)
        self.assertNotIn("mongodb+srv://user:password@example.mongodb.net/", rendered)


if __name__ == "__main__":
    unittest.main()

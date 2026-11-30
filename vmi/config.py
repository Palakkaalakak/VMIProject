"""Runtime settings (environment / .env driven). VMI methodology thresholds live in vmi.rules."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VMI_", env_file=".env", extra="ignore")

    data_dir: Path = ROOT / "data"
    db_url: str = ""  # default: sqlite in data_dir

    # Local app credentials and optional private GitHub runtime backups; never commit these values.
    admin_password: str = ""
    admin_second_password: str = ""
    github_token: str = ""
    backup_key: str = ""
    signup_enabled: bool = True
    github_backup_repo: str = ""
    import_legacy_to_admin: bool = False

    # SEC requires a descriptive User-Agent with contact info (fair-access policy).
    sec_user_agent: str = "VMI-Toolkit research vmi-toolkit@example.com"
    sec_max_rps: float = 8.0  # SEC limit is 10 req/s; stay under it

    # Interactive Brokers (TWS / IB Gateway). Paper 7497 / live 7496; Gateway paper 4002 / live 4001.
    ib_enabled: bool = True
    ib_host: str = "127.0.0.1"
    ib_port: int = 0  # 0 = find it: tries the usual ports of TWS and IB Gateway (see vmi.data.ib.AUTO_PORTS)
    ib_client_id: int = 17
    ib_market_data_type: int = 1  # 1 live, 2 frozen, 3 delayed, 4 delayed-frozen
    ib_connect_timeout: float = 4.0
    # IB fundamentals via a browser login on the portal site (vmi.data.ibportal, `sync --browser`).
    # Rate limit: IBKR documents ~10 requests/s per session for its Web API; the portal site's own limit is not
    # published, so stay at that and back off on HTTP 429 (client.RETRY_STATUSES).
    ib_portal_max_rps: float = 10.0
    ib_portal_autosync: bool = True  # app start: open the IBKR login window when the IB data is older than ttl_ib_portal
    ib_portal_workers: int = 8  # parallel tickers in `sync` (only in fast mode; the browser fallback is serial)
    capture_trade_context: bool = True  # store a trimmed VMI analysis on every paper trade (vmi/paper/context.py)

    # Optional local AI helper (Ollama). Off unless the Ollama server answers; nothing is ever sent outside this PC.
    # A reasoning model that fits 12 GB of VRAM, e.g. `ollama pull qwen3:14b`. Set VMI_AI_MODEL in .env to change it.
    ai_url: str = "http://127.0.0.1:11434"
    ai_model: str = "qwen3:14b"
    ai_timeout: float = 240.0
    # Web search for the moat AI's research: Tavily (free tier, tavily.com). Put VMI_TAVILY_API_KEY=... in .env (never committed).
    # Without a key the research falls back to DuckDuckGo / Bing, which block heavy automated use.
    tavily_api_key: str = ""

    # Cache TTLs (seconds)
    ttl_quote: int = 15
    ttl_history: int = 6 * 3600
    ttl_fundamentals: int = 7 * 24 * 3600
    ttl_estimates: int = 3 * 24 * 3600
    ttl_ib_portal: int = 14 * 24 * 3600  # IB gateway data (statements + analyst growth); refreshed by `sync`
    ttl_universe: int = 24 * 3600
    ttl_option_chain: int = 60

    scanner_workers: int = 4
    host: str = "127.0.0.1"  # this machine only; set VMI_HOST=0.0.0.0 to reach the app from other devices
    port: int = 8000

    @property
    def cache_dir(self) -> Path:
        p = self.data_dir / "cache"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def database_url(self) -> str:
        if self.db_url:
            return self.db_url
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{self.data_dir / 'vmi.db'}"


@lru_cache
def get_settings() -> Settings:
    return Settings()

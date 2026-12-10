# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This System Does

ENIGMA APEX is a professional prop-firm trading assistant ("training wheels for prop traders"). It wraps a trader's existing AlgoBox Enigma algo with:

- Real-time compliance monitoring for Apex, FTMO, TopStep, and MyFundedFX prop firm rules
- OCR-based signal reading from the AlgoBox screen (no API — it literally reads pixels)
- Kelly Criterion position sizing with statistical validity guards (minimum 30 trades)
- Multi-account dashboard for up to 6 simultaneous NinjaTrader/Tradovate charts
- AI first-principles guidance engine backed by a local SQLite database
- WebSocket server that pushes signals to connected dashboards and mobile clients
- Emergency stop protection triggered by drawdown or compliance breach

## Running the Application

**Primary entry point** (Streamlit UI):
```
streamlit run streamlit_app.py
```

**Alternative launchers** (all ultimately run the same Streamlit app):
```
python launch_streamlit.py          # auto-installs deps then launches app.py
python PRODUCTION_LAUNCH.py         # production mode
python START_COMPLETE_SYSTEM.py     # starts WebSocket server + Streamlit together
```

**WebSocket server only** (background, port 8765):
```
python system/enhanced_websocket_server.py
```

**Validate system integrity:**
```
python VALIDATE_SYSTEM.py
python syntax_check.py
```

**Environment variables:**
- `LOG_LEVEL` — `DEBUG` / `INFO` / `WARNING` / `ERROR` (default `INFO`)
- `LOG_FILE` — path for the rotating log file (default `enigma_apex.log`)
- `TESSERACT_CMD` — override Tesseract path (default `C:\Program Files\Tesseract-OCR\tesseract.exe`)

**Desktop requirements** (OCR features): OpenCV, pytesseract, mss, Pillow, psutil. These are optional — the app gracefully degrades when they're missing (cloud-safe stubs are in `streamlit_app.py`).

## Architecture

```
streamlit_app.py                    ← Primary UI; all Streamlit session state lives here
harrison_original_complete.py       ← Alternative self-contained UI (older codebase)
enigma_config.py                    ← ALL tunable numeric constants (edit here, not in algo code)
enigma_logging.py                   ← Call configure_logging() once at startup; all other modules use logging.getLogger(__name__)

system/
  advanced_risk_manager.py          ← SQLite-backed risk metrics (drawdown, Kelly, Sharpe, win-rate)
  apex_compliance_guardian.py       ← Tkinter GUI compliance monitor (ApexRules dataclass, self.rules)
  apex_compliance_guardian_streamlit.py ← Streamlit version of the compliance guardian
  chatgpt_agent_integration.py      ← FirstPrinciplesAI + EnigmaApexAIAgent + KellyOptimizationEngine
  enhanced_websocket_server.py      ← asyncio WebSocket server; broadcasts to dashboards + mobile
  multi_chart_ocr_coordinator.py    ← Manages 6-chart OCR threads; stores results in self.last_signals
  ocr_enigma_reader.py              ← Single-chart OCR: reads power score, confluence, MACVU via HSV masking
  streamlit_6_chart_dashboard.py    ← 6-chart Streamlit dashboard component
  streamlit_ocr_integration.py      ← Wires OCR reader into Streamlit session state

prop_firm_compliance_engine.py      ← Table-driven compliance rules for Apex + FTMO (PropFirmRules dataclass)
production_api_manager.py           ← Async Tradovate REST + WebSocket client (all HTTP via asyncio.to_thread)
secure_credential_manager.py        ← Fernet-encrypted credential storage in ~/.enigma_apex/credentials/
```

### Key data flows

1. **Signal detection**: `OCRSignalReader` (ocr_enigma_reader.py) grabs the screen region, HSV-masks for red/yellow/green pixels, runs Tesseract OCR for the numeric power score → produces an `EnigmaSignal` dataclass.

2. **Multi-chart**: `MultiChartOCRCoordinator` (multi_chart_ocr_coordinator.py) spawns one monitoring thread per chart; each calls `OCRSignalReader` and writes to `self.last_signals[chart_id]`. The Streamlit UI polls this dict.

3. **Compliance check**: `PropFirmComplianceEngine.check_violations()` receives an `account_data` dict (daily_pnl, balance, etc.) and looks up rules via `_APEX_TIERS` / `_FTMO_TIERS` table-driven tier lists. Returns a list of `ComplianceViolation` objects.

4. **Risk metrics**: `AdvancedRiskManager` reads/writes `enigma_apex_pro.db` (SQLite, WAL mode). All `fetchone()` results are null-guarded before indexing.

5. **AI guidance**: `FirstPrinciplesAI` (chatgpt_agent_integration.py) persists trade history in `ai_trading_analytics.db` and applies hardcoded first-principles rules (ATR multiples from `enigma_config.py`). Call `close()` explicitly when done to release the DB connection.

6. **WebSocket broadcast**: `EnhancedWebSocketServer` maintains a set of connected clients grouped by `ClientType`. Messages use the `MessageType` enum. The `ProductionWebSocketIntegration` import is optional (stub exists if the module is absent).

### Numeric constants

All algorithm-tuning values live in `enigma_config.py`. Never hardcode them in algorithm files. Current values:

| Constant | Default | Purpose |
|---|---|---|
| `KELLY_FRACTION_CAP` | 0.25 | Max Kelly fraction per trade |
| `ATR_STOP_LOSS_MULTIPLE` | 1.5 | Stop distance = ATR × this |
| `ATR_PROFIT_TARGET_MULTIPLE` | 2.0 | Target distance = ATR × this |
| `MIN_POWER_SCORE` | 15 | Minimum Enigma power score to trade |
| `OCR_ACTIVATION_PIXEL_THRESHOLD` | 100 | Minimum HSV pixels to call a level active |
| `OCR_CONFIDENCE_THRESHOLD` | 60 | Minimum Tesseract confidence score |

### Prop firm tier tables

Adding a new account tier means adding a dict to `_APEX_TIERS` or `_FTMO_TIERS` in `prop_firm_compliance_engine.py` — no method code changes needed.

### Credentials

`SecureCredentialManager` encrypts with Fernet (PBKDF2HMAC key derivation) and stores in `~/.enigma_apex/credentials/`. The OS keyring holds the master password. Pass `testing_mode=True` in tests to bypass the keyring prompt.

## Distribution

`ENIGMA_APEX_DESKTOP_CLEAN/` is a clean distribution copy kept in sync by `sync_desktop.py`. Do not edit files inside `ENIGMA_APEX_DESKTOP_CLEAN/` directly — edit the root/system/ originals and sync.

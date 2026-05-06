#!/usr/bin/env bash
#
# TradeExtract Pipeline Runner
# =============================
# End-to-end pipeline: fetch videos → transcribe → extract setups → store → report
#
# Usage:
#   ./scripts/run_pipeline.sh              # full run, all channels
#   ./scripts/run_pipeline.sh --channel ECKrown          # single channel
#   ./scripts/run_pipeline.sh --dry-run                 # skip storage
#   ./scripts/run_pipeline.sh --videos-per-channel 5     # limit videos per channel
#   ./scripts/run_pipeline.sh --config pipeline.prod.yaml  # custom config
#   ./scripts/run_pipeline.sh --help
#
# Environment (.env):
#   MONGODB_URL          MongoDB connection string
#   YT_PIPELINE_API_KEY   YouTube proxy bearer token
#   OPENAI_API_KEY       LLM bearer token
#

set -euo pipefail

# ── colours ──────────────────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
BOLD='\033[1m'
RESET='\033[0m'

log_info()  { echo -e "${BLUE}[INFO]${RESET} $*"; }
log_ok()    { echo -e "${GREEN}[OK]${RESET}   $*"; }
log_warn()  { echo -e "${YELLOW}[WARN]${RESET}  $*"; }
log_error() { echo -e "${RED}[ERROR]${RESET} $*"; }
log_step()  { echo -e "${BOLD}[STEP]${RESET}  $*"; }

# ── paths ──────────────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
CONFIG_FILE="${PROJECT_DIR}/pipeline.yaml"
EXPORT_FILE="${PROJECT_DIR}/output/trade_setups.json"
RUN_CONFIG_PATH="${CONFIG_FILE}"

# ── defaults ──────────────────────────────────────────────────────────────────
DRY_RUN=""
CHANNEL=""
VIDEOS_PER_CHANNEL=""
CUSTOM_CONFIG=""
LOG_LEVEL="INFO"
RUN_CONFIG_PATH=""
INCLUDE_TRANSCRIPT_RETRIES=""
INCLUDE_FAILED_ANALYSIS_RETRIES=""
SYNC_MODE="recent"
SYNC_MAX_VIDEOS=""

# ── parse args ────────────────────────────────────────────────────────────────
while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run)
            DRY_RUN="true"
            shift
            ;;
        --channel)
            CHANNEL="$2"
            shift 2
            ;;
        --videos-per-channel)
            VIDEOS_PER_CHANNEL="$2"
            shift 2
            ;;
        --config)
            CUSTOM_CONFIG="$2"
            shift 2
            ;;
        --log-level)
            LOG_LEVEL="$2"
            shift 2
            ;;
        --include-transcript-retries)
            INCLUDE_TRANSCRIPT_RETRIES="true"
            shift
            ;;
        --include-failed-analysis-retries)
            INCLUDE_FAILED_ANALYSIS_RETRIES="true"
            shift
            ;;
        --sync-mode)
            SYNC_MODE="$2"
            shift 2
            ;;
        --sync-max-videos)
            SYNC_MAX_VIDEOS="$2"
            shift 2
            ;;
        --help|-h)
            grep "^#" "${BASH_SOURCE[0]}" | sed 's/^# //; s/^#//' | head -20
            exit 0
            ;;
        *)
            log_error "Unknown argument: $1"
            exit 1
            ;;
    esac
done

# ── env check ────────────────────────────────────────────────────────────────
log_step "Checking environment..."

if [[ ! -f "${PROJECT_DIR}/.env" ]]; then
    log_error ".env file not found at ${PROJECT_DIR}/.env"
    exit 1
fi

# Load .env (support both exported and plain KEY=VALUE)
set -a
shopt -s expand_aliases
alias '=' '=' 2>/dev/null || true
# shellcheck source=/dev/null
source <(grep -v '^#' "${PROJECT_DIR}/.env" | grep -v '^[[:space:]]*$' | while IFS= read -r line; do
    key="${line%%=*}"; val="${line#*=}"
    # Only export lines that look like VAR=value
    if [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
        echo "export $key='$val'"
    fi
done)
set +a

# Verify required secrets
: "${MONGODB_URL:?MONGODB_URL not set in .env}"
: "${OPENAI_API_KEY:?OPENAI_API_KEY not set in .env}"
: "${YT_PIPELINE_API_KEY:?YT_PIPELINE_API_KEY not set in .env}"
log_ok "Environment loaded"

# ── uv check ─────────────────────────────────────────────────────────────────
if ! command -v uv &>/dev/null; then
    log_warn "uv not found, installing..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="${HOME}/.local/bin:$PATH"
fi

run_py() {
    uv run python "$@"
}

# ── build config arg ──────────────────────────────────────────────────────────
CONFIG_ARG=""
if [[ -n "$CUSTOM_CONFIG" ]]; then
    RUN_CONFIG_PATH="${CUSTOM_CONFIG}"
elif [[ -f "${PROJECT_DIR}/pipeline.prod.yaml" ]]; then
    RUN_CONFIG_PATH="${PROJECT_DIR}/pipeline.prod.yaml"
fi

# ── pre-run DB stats ─────────────────────────────────────────────────────────
log_step "Capturing pre-run database state..."
PRE_TOTAL=$(MONGODB_URL="${MONGODB_URL}" run_py -c "
from config import load_config
from storage import get_stats
from dotenv import load_dotenv
import os
load_dotenv('${PROJECT_DIR}/.env')
cfg = load_config('${RUN_CONFIG_PATH:-$CONFIG_FILE}')
try:
    s = get_stats(cfg)
    print(s.get('total', 0))
except: print(0)
" 2>/dev/null || echo "?")

log_info "Pre-run: ${PRE_TOTAL} setups in database"

# ── create output dir ─────────────────────────────────────────────────────────
mkdir -p "${PROJECT_DIR}/output"

# ── build python run args ─────────────────────────────────────────────────────
PY_RUN_ARGS=()
if [[ -n "$CHANNEL" ]]; then
    PY_RUN_ARGS+=(--channel "$CHANNEL")
fi
PY_RUN_ARGS+=(--log-level "$LOG_LEVEL")
PY_RUN_ARGS+=(--sync-mode "$SYNC_MODE")
if [[ -n "$VIDEOS_PER_CHANNEL" ]]; then
    PY_RUN_ARGS+=(--videos-per-channel "$VIDEOS_PER_CHANNEL")
fi
if [[ -n "$RUN_CONFIG_PATH" ]]; then
    PY_RUN_ARGS+=(--config "$RUN_CONFIG_PATH")
fi
if [[ -n "$DRY_RUN" ]]; then
    PY_RUN_ARGS+=(--dry-run)
fi
if [[ -n "$INCLUDE_TRANSCRIPT_RETRIES" ]]; then
    PY_RUN_ARGS+=(--include-transcript-retries)
fi
if [[ -n "$INCLUDE_FAILED_ANALYSIS_RETRIES" ]]; then
    PY_RUN_ARGS+=(--include-failed-analysis-retries)
fi
if [[ -n "$SYNC_MAX_VIDEOS" ]]; then
    PY_RUN_ARGS+=(--sync-max-videos "$SYNC_MAX_VIDEOS")
fi

# ── run pipeline ──────────────────────────────────────────────────────────────
log_step "Starting pipeline..."
log_info "Command: run_py ${PROJECT_DIR}/run.py ${PY_RUN_ARGS[*]}"

START_TIME=$(date +%s)
set +e
run_py "${PROJECT_DIR}/run.py" "${PY_RUN_ARGS[@]}" 2>&1 | tee "${PROJECT_DIR}/output/pipeline_run.log"
PIPELINE_EXIT=$?
set -e

END_TIME=$(date +%s)
ELAPSED=$((END_TIME - START_TIME))

if [[ ${PIPELINE_EXIT} -ne 0 ]]; then
    log_error "Pipeline failed with exit code ${PIPELINE_EXIT}"
    exit ${PIPELINE_EXIT}
fi

log_ok "Pipeline completed in ${ELAPSED}s"

# ── post-run DB stats ──────────────────────────────────────────────────────────
log_step "Post-run database state..."
run_py -c "
from config import load_config
from storage import get_stats, get_collection
from dotenv import load_dotenv
load_dotenv('${PROJECT_DIR}/.env')

cfg = load_config('${RUN_CONFIG_PATH:-$CONFIG_FILE}')
coll = get_collection(cfg)

stats = get_stats(cfg)
pending = coll.count_documents({'status': 'pending'})
monitoring = coll.count_documents({'status': 'monitoring'})
skipped = coll.count_documents({'status': 'skipped'})
hit_tp = coll.count_documents({'status': 'hit_tp'})

print()
print('  ╔══════════════════════════════════════╗')
print('  ║         DATABASE SUMMARY            ║')
print('  ╠══════════════════════════════════════╣')
print(f'  ║  Total setups:  {stats[\"total\"]:>6}               ║')
print(f'  ║  Pending:       {pending:>6}  (actionable)      ║')
print(f'  ║  Monitoring:    {monitoring:>6}               ║')
print(f'  ║  Skipped:       {skipped:>6}               ║')
print(f'  ║  Hit TP:        {hit_tp:>6}               ║')
print('  ╚══════════════════════════════════════╝')
print()

# Show pending setups with full detail
actionable = list(coll.find({'status': 'pending'}).sort('_id', -1))
if actionable:
    print('  PENDING (actionable) setups:')
    for s in actionable:
        entry = s.get('entry', {})
        if entry.get('zone_low'):
            price = f\"\${entry['zone_low']:,.0f}-\${entry['zone_high']:,.0f}\"
        elif entry.get('price'):
            price = f\"\${entry['price']:,.0f}\"
        else:
            price = 'no price'
        sl = s.get('stop_loss', {}).get('price')
        tps = [f\"\${t['price']:,.0f}\" for t in s.get('targets', [])]
        vid = s.get('source', {}).get('video_title', '?')[:45]
        print(f'    {s[\"asset\"][\"ticker\"]} {s[\"direction\"]} @{price}')
        print(f'      SL:{sl or \"MISSING\":<10} TPs:{\", \".join(tps) or \"none\":<15} [{vid}]')
else:
    print('  No pending (actionable) setups.')

# Show monitoring setups
mon = list(coll.find({'status': 'monitoring'}).sort('_id', -1))
if mon:
    print()
    print('  MONITORING setups:')
    for s in mon:
        entry = s.get('entry', {})
        if entry.get('zone_low'):
            price = f\"\${entry['zone_low']:,.0f}-\${entry['zone_high']:,.0f}\"
        elif entry.get('price'):
            price = f\"\${entry['price']:,.0f}\"
        else:
            price = 'no price'
        tps = [f\"\${t['price']:,.0f}\" for t in s.get('targets', [])]
        vid = s.get('source', {}).get('video_title', '?')[:45]
        print(f'    {s[\"asset\"][\"ticker\"]} {s[\"direction\"]} @{price}')
        print(f'      TPs:{\", \".join(tps) or \"none\":<15} [{vid}]')

print()
" 2>/dev/null

# ── top skip reasons ───────────────────────────────────────────────────────────
log_step "Top skip/reject reasons (last run)..."
run_py -c "
from config import load_config
from storage import get_collection
from dotenv import load_dotenv
from collections import Counter
import os
load_dotenv('${PROJECT_DIR}/.env')
cfg = load_config('${RUN_CONFIG_PATH:-$CONFIG_FILE}')
coll = get_collection(cfg)
from datetime import datetime, timedelta
cutoff = datetime.utcnow() - timedelta(hours=2)
recent = list(coll.find({'updated_at': {'\$gte': cutoff}}))
issues = Counter()
for s in recent:
    for i in s.get('quality_issues', []):
        if isinstance(i, dict):
            issues[i.get('code', '?')] += 1
if issues:
    print()
    print('  Top quality issues (last 2h):')
    for code, count in issues.most_common(10):
        print(f'    {code}: {count}')
    print()
" 2>/dev/null

log_ok "Done. Full log: ${PROJECT_DIR}/output/pipeline_run.log"
echo ""
echo "  To query pending setups via API:"
echo "    curl -s http://localhost:8000/api/v1/trade-setups?status=pending | jq ."
echo ""
echo "  To manually review monitoring setups:"
echo "    curl -s http://localhost:8000/api/v1/trade-setups?status=monitoring | jq ."
echo ""

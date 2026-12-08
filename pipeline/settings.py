"""Settings, read from environment variables so the same code runs locally and on OCI."""
import os

STORAGE = os.getenv("STORAGE", "local")              # "local" or "oci"
LOCAL_STORAGE_ROOT = os.getenv("LOCAL_STORAGE_ROOT", "./data/buckets")
DB_PATH = os.getenv("DB_PATH", "./data/pipeline.db")

INCOMING_BUCKET = os.getenv("INCOMING_BUCKET", "floorplans-incoming")
RAW_BUCKET = os.getenv("RAW_BUCKET", "floorplans-raw")              # retention rule on OCI
PAGES_BUCKET = os.getenv("PAGES_BUCKET", "floorplans-pages")
QUARANTINE_BUCKET = os.getenv("QUARANTINE_BUCKET", "floorplans-quarantine")
OUTPUT_BUCKET = os.getenv("OUTPUT_BUCKET", "floorplans-output")     # standard files + estimates

MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "500"))
VALIDATE_TIMEOUT_S = int(os.getenv("VALIDATE_TIMEOUT_S", "60"))
MAX_PASSWORD_ATTEMPTS = int(os.getenv("MAX_PASSWORD_ATTEMPTS", "5"))     # per file, then a lockout
PASSWORD_LOCKOUT_MIN = int(os.getenv("PASSWORD_LOCKOUT_MIN", "15"))
SMALL_PAGE_PT = 1000          # longest side under ~14 in is unusual for a plan sheet
THUMB_DPI = 72

# Standardizer
DEFAULT_FLOOR_HEIGHT_M = float(os.getenv("DEFAULT_FLOOR_HEIGHT_M", "3.0"))
REVIEW_CONFIDENCE = float(os.getenv("REVIEW_CONFIDENCE", "0.7"))   # below this -> manual review

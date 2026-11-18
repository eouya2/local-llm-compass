"""Shared masking for access logs and persisted runner messages."""
import os
import re

SENSITIVE = (
    (re.compile(r"\blc_(runner|enroll|install)_[A-Za-z0-9_-]+"), r"lc_\1_[REDACTED]"),
    (re.compile(r"\bhf_[A-Za-z0-9]{8,}"), "hf_[REDACTED]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [REDACTED]"),
    (re.compile(r"(/Users/|/home/|[A-Za-z]:[\\/]+Users[\\/]+)[^/\\\s\"']+"), r"\1[USER]"),
)


def mask_sensitive(text):
    owner = os.environ.get("LOCAL_OWNER_TOKEN", "")
    if len(owner) >= 32:
        text = text.replace(owner, "[REDACTED]")
    for pattern, replacement in SENSITIVE:
        text = pattern.sub(replacement, text)
    return text

"""Stage 01: Deterministic pre-checks and concurrent real-time network telemetry."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import re
from urllib.parse import parse_qs, urlparse

import httpx

from agents.schemas import (
    DeterministicTelemetry,
    DohCheck,
    DohHostResult,
    ExternalUpiCheck,
    SafeBrowsingCheck,
    UpiUriDetails,
)

STRICT_VPA_REGEX = re.compile(r"^[a-zA-Z0-9._-]{2,256}@[a-zA-Z]{2,64}$")
TEXT_VPA_REGEX = re.compile(
    r"(?<![a-zA-Z0-9._-])([a-zA-Z0-9._-]{2,256}@[a-zA-Z]{2,64})(?![.\w])"
)

URL_REGEX = re.compile(
    r"(?:https?://[^\s<>'\"()]+|(?:www\.)?[a-zA-Z0-9-]+\.[a-zA-Z]{2,}(?:/[^\s<>'\"()]*)?)",
    re.IGNORECASE,
)
UPI_URI_REGEX = re.compile(r"upi://(?:pay|collect)\?[^\s<>'\"()]+", re.IGNORECASE)

SHORTENER_DOMAINS = {
    "bit.ly",
    "tinyurl.com",
    "t.co",
    "t.ly",
    "cutt.ly",
    "rb.gy",
    "is.gd",
    "shorturl.at",
    "tiny.cc",
    "rebrand.ly",
    "ow.ly",
    "goo.gl",
    "s.id",
    "bit.do",
    "ngrok.io",
    "ngrok-free.app",
}

VPA_LURE_KEYWORDS = (
    "refund",
    "cashback",
    "kyc",
    "support",
    "helpdesk",
    "customercare",
    "care",
    "desk",
    "verify",
    "verification",
    "prize",
    "lottery",
    "reward",
    "claim",
    "ebill",
    "electricity",
    "billdesk",
    "unblock",
    "officer",
    "rbi",
    "npci",
    "gov",
    "official",
)

URGENCY_PATTERNS = [
    (r"\b(?:urgent|immediately|right now|act now|asap)\b", "Urgency language"),
    (
        r"\bwithin\s+\d+\s*(?:min|mins|minutes|hr|hrs|hour|hours)\b",
        "Artificial countdown deadline",
    ),
    (
        r"\b(?:account|upi|sim|card|power|electricity|connection)\s+(?:&|and)?\s*(?:upi\s+)?(?:will\s+be|getting|is)?\s*(?:blocked|suspended|deactivated|disconnected|frozen)\b",
        "Account/service termination threat",
    ),
    (
        r"\b(?:kyc|pan|aadhaar)\s+(?:expired|pending|update|verification|suspended|blocked)\b",
        "KYC compliance pressure",
    ),
    (r"\b(?:last|final)\s+(?:warning|notice|chance)\b", "Final-warning coercion"),
    (
        r"\b(?:legal action|police|arrest|penalty|fine)\b",
        "Legal intimidation language",
    ),
]

PIN_OR_QR_TRAP_PATTERNS = [
    (
        r"(?:enter|type|put|share).{0,35}(?:upi\s*pin|mpin|\bpin\b)",
        "Requests UPI PIN entry/sharing",
    ),
    (
        r"(?:upi\s*pin|\bpin\b).{0,55}(?:receive|credit|refund|cashback|get\s+money)",
        "PIN-for-refund / PIN-to-receive trap",
    ),
    (
        r"(?:receive|refund|cashback|credit).{0,80}(?:enter|approve).{0,35}(?:upi\s*pin|\bpin\b|collect)",
        "Refund claim paired with PIN/collect approval",
    ),
    (
        r"(?:scan).{0,35}(?:qr).{0,40}(?:receive|refund|cashback|credit|get\s+money)",
        "Scan-QR-to-receive money trap",
    ),
    (
        r"(?:accept|approve).{0,40}(?:collect|request).{0,50}(?:receive|refund|credit)",
        "Collect-request disguised as refund",
    ),
    (
        r"(?:download|install).{0,30}(?:anydesk|teamviewer|quick\s*support|rustdesk|\.apk)",
        "Remote-access or sideloaded APK lure",
    ),
]

EMAIL_TLDS = {
    "com",
    "in",
    "org",
    "net",
    "co",
    "io",
    "gov",
    "edu",
    "info",
    "biz",
    "ai",
    "app",
}


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _extract_upi_uris(text: str) -> list[UpiUriDetails]:
    results: list[UpiUriDetails] = []
    for raw in UPI_URI_REGEX.findall(text or ""):
        parsed = urlparse(raw)
        qs = parse_qs(parsed.query)
        results.append(
            UpiUriDetails(
                raw_uri=raw,
                pa=qs.get("pa", [None])[0],
                pn=qs.get("pn", [None])[0],
                am=qs.get("am", [None])[0],
                cu=qs.get("cu", [None])[0],
                tn=qs.get("tn", [None])[0],
                mc=qs.get("mc", [None])[0],
            )
        )
    return results


def _extract_vpas(
    message_text: str, upi_id: str, upi_uris: list[UpiUriDetails]
) -> list[str]:
    candidates: list[str] = []
    if upi_id:
        candidates.append(upi_id.strip())
    for uri in upi_uris:
        if uri.pa:
            candidates.append(uri.pa.strip())
    for match in TEXT_VPA_REGEX.findall(message_text or ""):
        suffix = match.split("@", 1)[1].lower()
        if suffix not in EMAIL_TLDS:
            candidates.append(match.strip())

    seen: set[str] = set()
    unique: list[str] = []
    for vpa in candidates:
        lowered = vpa.lower()
        if lowered not in seen:
            seen.add(lowered)
            unique.append(vpa)
    return unique


def _normalize_url(raw_url: str) -> str:
    cleaned = raw_url.rstrip(".,;:!?)]}")
    if not cleaned.lower().startswith(("http://", "https://")):
        cleaned = f"https://{cleaned}"
    return cleaned


def _extract_urls(text: str) -> tuple[list[str], list[str], list[str], list[str]]:
    urls: list[str] = []
    shortened: list[str] = []
    apk_links: list[str] = []
    ip_literals: list[str] = []
    seen: set[str] = set()

    sanitized = UPI_URI_REGEX.sub(" ", text or "")
    for match in URL_REGEX.findall(sanitized):
        # Skip UPI handles or emails mistakenly picked up without scheme
        if "@" in match and not match.lower().startswith(("http://", "https://")):
            continue
        # Skip plain currency amounts like Rs.4850 or decimals like 4.85
        if not match.lower().startswith(("http://", "https://", "www.")):
            if re.match(r"^(?:rs|inr|mr|ms|dr)\.", match, re.IGNORECASE):
                continue
        norm = _normalize_url(match)
        parsed = urlparse(norm)
        host = (parsed.hostname or "").lower()
        if not host or "." not in host:
            continue
        if norm not in seen:
            seen.add(norm)
            urls.append(norm)
            if _is_ip_literal(host):
                ip_literals.append(norm)
            if host in SHORTENER_DOMAINS or any(
                host.endswith(f".{d}") for d in SHORTENER_DOMAINS
            ):
                shortened.append(norm)
            if (
                parsed.path.lower().endswith(".apk")
                or ".apk" in parsed.query.lower()
                or "ngrok" in host
            ):
                apk_links.append(norm)
        if len(urls) >= 5:
            break

    return urls, shortened, apk_links, ip_literals


async def _check_safe_browsing(
    client: httpx.AsyncClient, urls: list[str]
) -> SafeBrowsingCheck:
    api_key = os.getenv("SAFE_BROWSING_API_KEY", "").strip()
    if not api_key:
        return SafeBrowsingCheck(
            status="skipped", detail="SAFE_BROWSING_API_KEY not configured."
        )
    if not urls:
        return SafeBrowsingCheck(
            status="skipped", detail="No URLs detected to check."
        )

    endpoint = f"https://safebrowsing.googleapis.com/v4/threatMatches:find?key={api_key}"
    payload = {
        "client": {"clientId": "rakshak-upi", "clientVersion": "1.0.0"},
        "threatInfo": {
            "threatTypes": [
                "MALWARE",
                "SOCIAL_ENGINEERING",
                "UNWANTED_SOFTWARE",
                "POTENTIALLY_HARMFUL_APPLICATION",
            ],
            "platformTypes": ["ANY_PLATFORM"],
            "threatEntryTypes": ["URL"],
            "threatEntries": [{"url": u} for u in urls[:10]],
        },
    }

    try:
        resp = await client.post(endpoint, json=payload)
        resp.raise_for_status()
        data = resp.json()
        matches = data.get("matches", [])
        if matches:
            flagged = list(
                {
                    m.get("threat", {}).get("url", "")
                    for m in matches
                    if m.get("threat")
                }
            )
            return SafeBrowsingCheck(
                status="threat_found",
                detail=f"Google Safe Browsing flagged {len(flagged)} URL(s).",
                flagged_urls=flagged,
            )
        return SafeBrowsingCheck(
            status="clean",
            detail=f"Checked {len(urls[:10])} URL(s); no known Safe Browsing threats found.",
        )
    except Exception as exc:
        return SafeBrowsingCheck(
            status="error",
            detail=f"Safe Browsing lookup failed: {exc.__class__.__name__}",
        )


async def _resolve_single_host_doh(
    client: httpx.AsyncClient, hostname: str
) -> DohHostResult:
    try:
        resp = await client.get(
            "https://dns.google/resolve",
            params={"name": hostname, "type": "A"},
            headers={"Accept": "application/dns-json"},
        )
        resp.raise_for_status()
        data = resp.json()
        dns_status = data.get("Status")
        answers = data.get("Answer", []) or []
        ips = [
            a.get("data", "")
            for a in answers
            if a.get("type") == 1 and a.get("data")
        ]

        if dns_status == 3:
            return DohHostResult(
                hostname=hostname,
                status="nxdomain",
                detail="Domain does not exist (NXDOMAIN).",
            )
        if ips:
            return DohHostResult(
                hostname=hostname,
                status="resolved",
                ip_addresses=ips[:5],
                detail=f"Resolved to {', '.join(ips[:3])}",
            )
        return DohHostResult(
            hostname=hostname,
            status="no_a_record",
            detail="No IPv4 A record returned.",
        )
    except Exception as exc:
        return DohHostResult(
            hostname=hostname,
            status="error",
            detail=f"DoH error: {exc.__class__.__name__}",
        )


async def _check_dns_doh(client: httpx.AsyncClient, urls: list[str]) -> DohCheck:
    if not urls:
        return DohCheck(
            status="skipped", detail="No URLs detected for DNS resolution."
        )

    hostnames: list[str] = []
    seen: set[str] = set()
    for u in urls:
        host = (urlparse(u).hostname or "").lower()
        if host and host not in seen and not _is_ip_literal(host):
            seen.add(host)
            hostnames.append(host)

    if not hostnames:
        return DohCheck(
            status="skipped", detail="No resolvable domain hostnames extracted."
        )

    results = await asyncio.gather(
        *(_resolve_single_host_doh(client, h) for h in hostnames[:5])
    )
    anomalies = [
        r for r in results if r.status in ("nxdomain", "no_a_record", "error")
    ]
    if anomalies:
        return DohCheck(
            status="anomalies_found",
            detail=f"Resolved {len(results)} host(s); {len(anomalies)} had DNS anomalies.",
            hosts=list(results),
        )
    return DohCheck(
        status="ok",
        detail=f"Resolved {len(results)} host(s) cleanly via Google DoH.",
        hosts=list(results),
    )


async def _check_external_upi_webhook(
    client: httpx.AsyncClient, vpas: list[str]
) -> ExternalUpiCheck:
    webhook_url = os.getenv("UPI_CHECK_API_URL", "").strip()
    api_key = os.getenv("UPI_CHECK_API_KEY", "").strip()
    if not webhook_url or not api_key:
        return ExternalUpiCheck(
            status="skipped",
            detail="External UPI verification API not configured.",
        )
    if not vpas:
        return ExternalUpiCheck(
            status="skipped", detail="No UPI ID/VPA detected to verify."
        )

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "x-api-key": api_key,
    }

    try:
        resp = await client.post(
            webhook_url,
            json={"upi_id": vpas[0], "all_vpas": vpas},
            headers=headers,
        )
        resp.raise_for_status()
        data = resp.json()
        flagged = bool(
            data.get("flagged")
            or data.get("is_risky")
            or data.get("risk_level") == "HIGH"
        )
        return ExternalUpiCheck(
            status="flagged" if flagged else "ok",
            detail=str(
                data.get("detail")
                or data.get("message")
                or "External UPI check completed."
            ),
            risk_flag=str(data.get("risk_flag") or data.get("risk_level") or ""),
        )
    except Exception as exc:
        return ExternalUpiCheck(
            status="error",
            detail=f"External UPI webhook failed: {exc.__class__.__name__}",
        )


async def run_realtime_checks(
    message_text: str, upi_id: str
) -> DeterministicTelemetry:
    """Execute deterministic heuristics + concurrent live network checks."""
    cleaned_upi = (upi_id or "").strip()
    combined_text = "\n".join(part for part in (message_text, cleaned_upi) if part)
    upi_uris = _extract_upi_uris(combined_text)
    vpas = _extract_vpas(message_text, cleaned_upi, upi_uris)

    # Check handle mismatch if user entered a VPA that differs from a URI payee or message VPA
    handle_mismatch = False
    if cleaned_upi and len(vpas) > 1:
        handle_mismatch = any(v.lower() != cleaned_upi.lower() for v in vpas[1:])

    vpa_syntax_valid: bool | None = None
    if vpas:
        vpa_syntax_valid = all(bool(STRICT_VPA_REGEX.match(v)) for v in vpas)

    vpa_lure_hits: list[str] = []
    for vpa in vpas:
        prefix = vpa.split("@", 1)[0].lower()
        for kw in VPA_LURE_KEYWORDS:
            if kw in prefix and kw not in vpa_lure_hits:
                vpa_lure_hits.append(kw)

    uri_notes = " ".join(u.tn for u in upi_uris if u.tn)
    scan_text = f"{combined_text}\n{uri_notes}".strip()

    urgency_hits = [
        label
        for pattern, label in URGENCY_PATTERNS
        if re.search(pattern, scan_text, re.IGNORECASE)
    ]
    pin_qr_hits = [
        label
        for pattern, label in PIN_OR_QR_TRAP_PATTERNS
        if re.search(pattern, scan_text, re.IGNORECASE)
    ]

    urls, shortened_urls, apk_links, ip_literal_urls = _extract_urls(combined_text)

    timeout = httpx.Timeout(5.0, connect=3.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        safe_browsing, dns_doh, external_upi = await asyncio.gather(
            _check_safe_browsing(client, urls),
            _check_dns_doh(client, urls),
            _check_external_upi_webhook(client, vpas),
        )

    return DeterministicTelemetry(
        detected_vpas=vpas,
        vpa_syntax_valid=vpa_syntax_valid,
        vpa_lure_keywords=vpa_lure_hits,
        handle_mismatch_detected=handle_mismatch,
        urgency_signals=urgency_hits,
        pin_or_qr_trap_signals=pin_qr_hits,
        extracted_urls=urls,
        shortened_urls=shortened_urls,
        apk_links=apk_links,
        ip_literal_urls=ip_literal_urls,
        upi_uris=upi_uris,
        safe_browsing=safe_browsing,
        dns_doh=dns_doh,
        external_upi_check=external_upi,
    )

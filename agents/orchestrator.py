"""4-stage multimodal multi-agent orchestrator for Rakshak UPI."""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import time
from pathlib import Path
from typing import TypeVar

from google import genai
from google.genai import types
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

from agents.prompts import (
    ADVISOR_SYSTEM_PROMPT,
    EXTRACTOR_SYSTEM_PROMPT,
    INTENT_SYSTEM_PROMPT,
    VERIFIER_SYSTEM_PROMPT,
)
from agents.schemas import (
    AdvisorOutput,
    AgentTrace,
    DeterministicTelemetry,
    EvidenceItem,
    ExtractorOutput,
    IntentAnalysis,
    RakshakResponse,
    StageTiming,
    VerifierAnalysis,
)
from tools.realtime_checks import run_realtime_checks

MODEL_NAME = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_IMAGE_DIMENSION = 1600
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

T = TypeVar("T", bound=BaseModel)
_CLIENT_CACHE: dict[str, genai.Client] = {}

AMOUNT_REGEX = re.compile(
    r"(?:rs\.?|inr|₹)\s*([0-9,]+(?:\.[0-9]{1,2})?)", re.IGNORECASE
)
AMBIGUOUS_FEE_REGEX = re.compile(
    r"\b(?:redelivery|parcel|courier|booking\s+advance|advance\s+fee|customs|delivery\s+charge|token\s+amount)\b",
    re.IGNORECASE,
)
IMPERSONATION_REGEX = re.compile(
    r"\b(?:sbi|hdfc|icici|axis|rbi|npci|bank\s+account|electricity\s+bill|kyc|pan|aadhaar|customer\s+care|helpdesk)\b",
    re.IGNORECASE,
)


class ConfigurationError(RuntimeError):
    """Raised when required API credentials are missing."""


class InvalidImageError(ValueError):
    """Raised when an uploaded image is unreadable, unsupported, or oversized."""


def reload_local_env(override: bool = False) -> None:
    """Load key=value pairs from .env if present."""
    if not ENV_FILE.is_file():
        return
    for raw_line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value:
            if override:
                os.environ[key] = value
            else:
                os.environ.setdefault(key, value)


def get_effective_gemini_key(api_key_override: str | None = None) -> str:
    """Resolve Gemini API key from request override, env vars, or .env file."""
    if api_key_override and api_key_override.strip():
        return api_key_override.strip()
    key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not key:
        reload_local_env(override=False)
        key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    return key


def _get_gemini_client(api_key: str) -> genai.Client:
    if not api_key:
        raise ConfigurationError(
            "GEMINI_API_KEY (or GOOGLE_API_KEY) is not set. Configure it in .env or environment variables."
        )
    use_vertex = (
        os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower()
        in ("1", "true", "yes")
    )
    cache_key = f"{'vertex' if use_vertex else 'dev'}:{api_key}"
    client = _CLIENT_CACHE.get(cache_key)
    if client is None:
        client = (
            genai.Client(vertexai=True, api_key=api_key)
            if use_vertex
            else genai.Client(api_key=api_key)
        )
        _CLIENT_CACHE[cache_key] = client
    return client


def _validate_and_normalize_image(image_bytes: bytes) -> tuple[bytes, str]:
    """Verify image integrity with Pillow and normalize size/format for Gemini."""
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise InvalidImageError("Uploaded image exceeds the 10 MB size limit.")

    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img.verify()

        with Image.open(io.BytesIO(image_bytes)) as img:
            img = img.convert("RGB")
            if max(img.size) > MAX_IMAGE_DIMENSION:
                img.thumbnail(
                    (MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION),
                    Image.Resampling.LANCZOS,
                )
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=88, optimize=True)
            return out.getvalue(), "image/jpeg"
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise InvalidImageError(
            "Uploaded file is not a valid image (supported: PNG, JPEG, WEBP, GIF)."
        ) from exc


async def _call_structured_agent(
    client: genai.Client,
    *,
    system_prompt: str,
    contents: list[object],
    response_model: type[T],
    temperature: float = 0.1,
) -> T:
    """Invoke Gemini 2.5 Flash asynchronously with strict JSON schema output."""
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        temperature=temperature,
        response_mime_type="application/json",
        response_schema=response_model,
    )
    response = await client.aio.models.generate_content(
        model=MODEL_NAME,
        contents=contents,
        config=config,
    )

    if response.parsed is not None and isinstance(response.parsed, response_model):
        return response.parsed

    raw_text = (response.text or "").strip()
    if not raw_text:
        raise RuntimeError(
            f"Empty response returned by {MODEL_NAME} for {response_model.__name__}."
        )
    return response_model.model_validate_json(raw_text)


def _run_local_heuristic_fallback(
    *,
    message_text: str,
    upi_id: str,
    image_attached: bool,
    telemetry: DeterministicTelemetry,
    capture_stage: StageTiming,
    pipeline_start: float,
) -> RakshakResponse:
    """Transparent deterministic fallback when GEMINI_API_KEY is not configured yet."""
    t_ext_start = time.perf_counter()
    modalities = []
    if message_text:
        modalities.append("text")
    if upi_id:
        modalities.append("upi_id")
    if image_attached:
        modalities.append("image")

    text_lower = (message_text or "").lower()
    amt_match = AMOUNT_REGEX.search(message_text or "")
    amount_inr = amt_match.group(1) if amt_match else "Not specified"
    if amount_inr == "Not specified" and telemetry.upi_uris and telemetry.upi_uris[0].am:
        amount_inr = telemetry.upi_uris[0].am

    if "collect" in text_lower:
        direction = "COLLECT_REQUEST"
    elif any(k in text_lower for k in ("refund", "cashback", "prize", "receive")):
        direction = "RECEIVE_IN"
    elif any(k in text_lower for k in ("pay", "send", "bill", "charge", "fee")):
        direction = "PAY_OUT"
    else:
        direction = "UNCLEAR"

    primary_vpa = telemetry.detected_vpas[0] if telemetry.detected_vpas else "None"
    missing: list[str] = []
    if image_attached:
        missing.append(
            "Screenshot/QR visual OCR skipped (add GEMINI_API_KEY to enable Gemini 2.5 Flash vision)."
        )
    if not telemetry.detected_vpas:
        missing.append("No UPI ID / VPA detected in text inputs.")

    extractor_out = ExtractorOutput(
        input_modalities=modalities or ["text"],
        transcribed_image_text="",
        payment_direction=direction,
        claimed_entity="See message context (local extractor)",
        claimed_purpose=(message_text[:110] + "...") if len(message_text) > 110 else (message_text or "UPI handle check"),
        amount_inr=amount_inr,
        extracted_upi_handle=primary_vpa,
        extracted_urls=telemetry.extracted_urls,
        missing_or_unreadable_details=missing,
    )
    ext_ms = int((time.perf_counter() - t_ext_start) * 1000)

    # Stage 03A: Local Intent Analysis
    t_int_start = time.perf_counter()
    has_pin_trap = bool(telemetry.pin_or_qr_trap_signals)
    has_urgency = bool(telemetry.urgency_signals)
    has_impersonation = bool(IMPERSONATION_REGEX.search(message_text or ""))
    has_ambiguous_fee = bool(AMBIGUOUS_FEE_REGEX.search(message_text or ""))

    se_score = 8
    tactics: list[str] = []
    if has_pin_trap:
        se_score += 65
        tactics.extend(telemetry.pin_or_qr_trap_signals)
    if has_urgency:
        se_score += min(35, 16 * len(telemetry.urgency_signals))
        tactics.extend(telemetry.urgency_signals)
    if has_impersonation and (has_urgency or has_pin_trap or telemetry.vpa_lure_keywords):
        se_score += 20
        tactics.append("Authority/bank/utility impersonation context")
    if has_ambiguous_fee and not has_pin_trap:
        se_score = max(se_score, 45)
        tactics.append("Unverified courier/advance fee request")
    se_score = min(100, se_score)

    intent_out = IntentAnalysis(
        social_engineering_score=se_score,
        urgency_or_coercion_detected=has_urgency,
        brand_or_kyc_impersonation_detected=has_impersonation and (has_urgency or bool(telemetry.vpa_lure_keywords)),
        pin_for_refund_or_qr_trap_detected=has_pin_trap,
        tactics_identified=tactics,
        reasoning=(
            "Rule-based social engineering scan detected high-risk manipulation patterns."
            if se_score >= 70
            else "Moderate ambiguity detected; independent verification recommended."
            if se_score >= 31
            else "No urgency, coercion, or PIN-for-refund traps detected in text."
        ),
        benign_context_notes=(
            "Coherent payment wording without coercion or PIN-to-receive lures."
            if se_score <= 30
            else "Limited benign context; high-pressure or unverified elements dominate."
        ),
    )
    int_ms = int((time.perf_counter() - t_int_start) * 1000)

    # Stage 03B: Local Artifact Verifier
    t_ver_start = time.perf_counter()
    art_score = 8
    findings: list[str] = []
    contradictions: list[str] = []

    if telemetry.vpa_syntax_valid is False:
        art_score += 30
        findings.append("Invalid UPI VPA syntax detected.")
    if telemetry.vpa_lure_keywords:
        art_score += min(45, 22 + 10 * len(telemetry.vpa_lure_keywords))
        findings.append(
            f"UPI handle contains high-risk lure keyword(s): {', '.join(telemetry.vpa_lure_keywords)}."
        )
    if telemetry.handle_mismatch_detected:
        art_score += 35
        contradictions.append("Entered UPI ID does not match UPI handle embedded in text/URI.")
    if telemetry.shortened_urls:
        art_score += 35
        findings.append(f"Shortened/obfuscated URL(s) detected: {', '.join(telemetry.shortened_urls)}.")
    if telemetry.apk_links:
        art_score += 45
        findings.append(f"Suspicious APK/tunnel link(s): {', '.join(telemetry.apk_links)}.")
    if telemetry.ip_literal_urls:
        art_score += 40
        findings.append(f"Raw IP-literal URL(s): {', '.join(telemetry.ip_literal_urls)}.")
    if telemetry.safe_browsing.status == "threat_found":
        art_score += 60
        findings.append(telemetry.safe_browsing.detail)
    if telemetry.dns_doh.status == "anomalies_found":
        art_score += 20
        findings.append(telemetry.dns_doh.detail)
    if telemetry.external_upi_check.status == "flagged":
        art_score += 50
        findings.append(telemetry.external_upi_check.detail)
    if has_ambiguous_fee and primary_vpa != "None" and not telemetry.vpa_lure_keywords:
        art_score = max(art_score, 48)
        findings.append(f"Unverified courier/seller handle ({primary_vpa}) requesting advance/redelivery fee.")

    art_score = min(100, art_score)

    if not telemetry.detected_vpas:
        handle_align = "NO_HANDLE"
    elif telemetry.vpa_lure_keywords or telemetry.handle_mismatch_detected:
        handle_align = "SUSPICIOUS_MISMATCH"
    elif has_ambiguous_fee:
        handle_align = "UNVERIFIABLE"
    else:
        handle_align = "COHERENT"

    if telemetry.safe_browsing.status == "threat_found" or telemetry.apk_links:
        link_risk = "MALICIOUS"
    elif telemetry.shortened_urls or telemetry.ip_literal_urls or telemetry.dns_doh.status == "anomalies_found":
        link_risk = "SUSPICIOUS"
    elif telemetry.extracted_urls:
        link_risk = "CLEAN"
    else:
        link_risk = "NOT_APPLICABLE"

    verifier_out = VerifierAnalysis(
        artifact_risk_score=art_score,
        handle_brand_alignment=handle_align,
        link_and_network_risk=link_risk,
        cross_modal_contradictions=contradictions,
        technical_findings=findings or ["No technical handle or URL anomalies detected locally."],
        reasoning="Deterministic handle, URL, and real-time network telemetry audit completed.",
    )
    ver_ms = int((time.perf_counter() - t_ver_start) * 1000)

    # Stage 04: Advisor synthesis
    t_adv_start = time.perf_counter()
    combined_score = min(100, max(se_score, art_score, int(0.55 * se_score + 0.55 * art_score)))
    if combined_score >= 70:
        risk_level = "HIGH"
        primary_action = "REPORT_AND_BLOCK"
        headline = "High-risk UPI scam indicators detected — do NOT pay or enter your UPI PIN."
        summary = (
            "Multiple corroborating red flags were found across the message wording, UPI handle, or links. "
            "Remember: you NEVER need to enter your UPI PIN, approve a collect request, or click an SMS link to receive a refund or keep your bank account active."
        )
        steps = [
            "Do NOT enter your UPI PIN, approve any collect request, or click links in this message.",
            "Block and report the sender number and UPI ID inside your UPI app and WhatsApp/SMS.",
            "Verify any real bank or utility issue only via the official app or helpline on your card/bill.",
            "If money was debited or credentials were shared, call Helpline 1930 immediately and file a report at cybercrime.gov.in.",
        ]
    elif combined_score >= 31:
        risk_level = "MEDIUM"
        primary_action = "VERIFY_INDEPENDENTLY"
        headline = "Unverified or ambiguous payment request — pause and confirm independently."
        summary = (
            "This request contains ambiguous details (such as an unverified handle or small advance/redelivery fee) "
            "that cannot be confirmed from the message alone. Contact the official company or seller via a trusted channel before sending money."
        )
        steps = [
            "Pause before paying and verify the order/parcel directly on the official merchant or courier app.",
            "Confirm the exact registered payee name displayed in your UPI app matches the expected recipient.",
            "Never enter your UPI PIN if someone claims you are receiving money rather than sending it.",
        ]
    else:
        risk_level = "LOW"
        primary_action = "VERIFY_INDEPENDENTLY"
        headline = "Coherent payment context with no obvious scam signals detected."
        summary = (
            "No urgency tactics, PIN-for-refund traps, suspicious lure handles, or phishing links were detected. "
            "Still verify the merchant's verified name inside your UPI app before confirming the payment."
        )
        steps = [
            "Verify the recipient name shown inside your UPI app matches the store or person you intend to pay.",
            "Double-check the exact payment amount before entering your UPI PIN.",
        ]

    evidence: list[EvidenceItem] = []
    for sig in telemetry.pin_or_qr_trap_signals:
        evidence.append(EvidenceItem(tag="PIN / QR Trap", source="intent_agent", severity="HIGH", detail=sig))
    for sig in telemetry.urgency_signals:
        evidence.append(EvidenceItem(tag="Urgency / Coercion", source="intent_agent", severity="HIGH" if has_pin_trap or telemetry.shortened_urls else "MEDIUM", detail=sig))
    if telemetry.vpa_lure_keywords:
        evidence.append(
            EvidenceItem(
                tag="Suspicious UPI Handle",
                source="verifier_agent",
                severity="HIGH",
                detail=f"Lure/impersonation term(s) in VPA ({primary_vpa}): {', '.join(telemetry.vpa_lure_keywords)}.",
            )
        )
    if telemetry.shortened_urls:
        evidence.append(
            EvidenceItem(
                tag="Shortened URL",
                source="verifier_agent",
                severity="HIGH",
                detail=f"Obfuscated link detected: {', '.join(telemetry.shortened_urls)}.",
            )
        )
    if telemetry.handle_mismatch_detected:
        evidence.append(
            EvidenceItem(
                tag="Handle Mismatch",
                source="verifier_agent",
                severity="HIGH",
                detail=f"Conflicting UPI handles detected: {', '.join(telemetry.detected_vpas)}.",
            )
        )
    if not evidence:
        evidence.append(
            EvidenceItem(
                tag="Coherent Context" if risk_level == "LOW" else "Unverified Request",
                source="verifier_agent",
                severity="LOW" if risk_level == "LOW" else "MEDIUM",
                detail=verifier_out.technical_findings[0],
            )
        )

    adv_ms = int((time.perf_counter() - t_adv_start) * 1000)
    total_ms = int((time.perf_counter() - pipeline_start) * 1000)

    stages = [
        capture_stage,
        StageTiming(
            stage="02 UNDERSTAND",
            agent="extractor_agent",
            status="completed",
            duration_ms=ext_ms,
            summary=f"Local parse | Direction: {extractor_out.payment_direction} | Amount: {extractor_out.amount_inr}",
        ),
        StageTiming(
            stage="03A CROSS-CHECK",
            agent="intent_agent",
            status="completed",
            duration_ms=int_ms,
            summary=f"Local heuristic score: {intent_out.social_engineering_score}/100 | Tactics: {len(intent_out.tactics_identified)}",
        ),
        StageTiming(
            stage="03B CROSS-CHECK",
            agent="verifier_agent",
            status="completed",
            duration_ms=ver_ms,
            summary=f"Artifact risk: {verifier_out.artifact_risk_score}/100 | Handle: {verifier_out.handle_brand_alignment}",
        ),
        StageTiming(
            stage="04 EXPLAIN",
            agent="advisor_agent",
            status="completed",
            duration_ms=adv_ms,
            summary=f"Verdict: {risk_level} ({combined_score}/100) -> {primary_action}",
        ),
    ]

    return RakshakResponse(
        risk_level=risk_level,
        risk_score=combined_score,
        primary_action=primary_action,
        headline=headline,
        plain_language_summary=summary,
        evidence=evidence,
        recommended_next_steps=steps,
        cyber_safety_guidance=(
            "For suspected UPI fraud or unauthorized debits in India, immediately call the National Cyber Crime Helpline 1930 "
            "or report online at cybercrime.gov.in, and notify your bank's fraud desk."
        ),
        uncertainty_note=(
            "Running in Local Deterministic Mode because GEMINI_API_KEY is not configured yet (image OCR and LLM cross-modal reasoning are skipped). "
            "Add your GEMINI_API_KEY in .env or the top bar to enable full Gemini 2.5 Flash multimodal multi-agent analysis."
        ),
        telemetry=telemetry,
        trace=AgentTrace(
            model="local-heuristic-fallback (add GEMINI_API_KEY for gemini-2.5-flash)",
            total_duration_ms=total_ms,
            stages=stages,
            extractor=extractor_out,
            intent=intent_out,
            verifier=verifier_out,
        ),
    )


async def run_inspection_pipeline(
    *,
    message_text: str,
    upi_id: str,
    image_bytes: bytes | None = None,
    api_key_override: str | None = None,
    allow_local_fallback: bool = True,
) -> RakshakResponse:
    """Run the 4-stage Rakshak UPI pipeline: CAPTURE -> UNDERSTAND -> CROSS-CHECK -> EXPLAIN."""
    pipeline_start = time.perf_counter()
    gemini_key = get_effective_gemini_key(api_key_override)

    if not gemini_key and not allow_local_fallback:
        raise ConfigurationError(
            "GEMINI_API_KEY (or GOOGLE_API_KEY) is not set. Configure it in .env or environment variables."
        )

    stages: list[StageTiming] = []

    # STAGE 01: CAPTURE + DETERMINISTIC & REAL-TIME PRE-CHECKS (in parallel with image normalization)
    t0 = time.perf_counter()
    realtime_task = run_realtime_checks(
        message_text=message_text,
        upi_id=upi_id,
    )
    if image_bytes is not None:
        telemetry, normalized_image = await asyncio.gather(
            realtime_task,
            asyncio.to_thread(_validate_and_normalize_image, image_bytes),
        )
    else:
        telemetry = await realtime_task
        normalized_image = None
    t1 = time.perf_counter()

    capture_stage = StageTiming(
        stage="01 CAPTURE",
        agent="realtime_checks",
        status="completed",
        duration_ms=int((t1 - t0) * 1000),
        summary=(
            f"Detected {len(telemetry.detected_vpas)} VPA(s), "
            f"{len(telemetry.extracted_urls)} URL(s), "
            f"Safe Browsing: {telemetry.safe_browsing.status}, "
            f"DoH: {telemetry.dns_doh.status}, "
            f"UPI Check: {telemetry.external_upi_check.status}."
        ),
    )

    if not gemini_key:
        return _run_local_heuristic_fallback(
            message_text=message_text,
            upi_id=upi_id,
            image_attached=normalized_image is not None,
            telemetry=telemetry,
            capture_stage=capture_stage,
            pipeline_start=pipeline_start,
        )

    client = _get_gemini_client(gemini_key)
    stages.append(capture_stage)

    # STAGE 02: UNDERSTAND — extractor_agent (Multimodal)
    t0 = time.perf_counter()
    extractor_payload = {
        "message_text": message_text or "(none)",
        "upi_id": upi_id or "(none)",
        "image_attached": normalized_image is not None,
        "deterministic_telemetry": telemetry.model_dump(),
    }
    extractor_contents: list[object] = [
        "Extract structured payment facts from the following inputs:\n"
        + json.dumps(extractor_payload, ensure_ascii=False, indent=2)
    ]
    if normalized_image is not None:
        img_data, mime_type = normalized_image
        extractor_contents.append(
            types.Part.from_bytes(data=img_data, mime_type=mime_type)
        )

    extractor_output = await _call_structured_agent(
        client,
        system_prompt=EXTRACTOR_SYSTEM_PROMPT,
        contents=extractor_contents,
        response_model=ExtractorOutput,
    )
    t1 = time.perf_counter()
    stages.append(
        StageTiming(
            stage="02 UNDERSTAND",
            agent="extractor_agent",
            status="completed",
            duration_ms=int((t1 - t0) * 1000),
            summary=(
                f"Direction: {extractor_output.payment_direction} | "
                f"Claimed: {extractor_output.claimed_entity} | "
                f"Amount: {extractor_output.amount_inr}"
            ),
        )
    )

    # STAGE 03: CROSS-CHECK — intent_agent || verifier_agent (Parallel)
    shared_context = {
        "raw_message_text": message_text or "(none)",
        "raw_upi_id": upi_id or "(none)",
        "extractor_output": extractor_output.model_dump(),
        "deterministic_telemetry": telemetry.model_dump(),
    }
    shared_json = json.dumps(shared_context, ensure_ascii=False, indent=2)

    async def _run_intent() -> tuple[IntentAnalysis, int]:
        s = time.perf_counter()
        res = await _call_structured_agent(
            client,
            system_prompt=INTENT_SYSTEM_PROMPT,
            contents=[f"Analyze social engineering and intent:\n{shared_json}"],
            response_model=IntentAnalysis,
        )
        return res, int((time.perf_counter() - s) * 1000)

    async def _run_verifier() -> tuple[VerifierAnalysis, int]:
        s = time.perf_counter()
        res = await _call_structured_agent(
            client,
            system_prompt=VERIFIER_SYSTEM_PROMPT,
            contents=[
                f"Verify handles, links, telemetry, and cross-modal consistency:\n{shared_json}"
            ],
            response_model=VerifierAnalysis,
        )
        return res, int((time.perf_counter() - s) * 1000)

    (intent_output, intent_ms), (verifier_output, verifier_ms) = await asyncio.gather(
        _run_intent(),
        _run_verifier(),
    )

    stages.append(
        StageTiming(
            stage="03A CROSS-CHECK",
            agent="intent_agent",
            status="completed",
            duration_ms=intent_ms,
            summary=(
                f"Social engineering score: {intent_output.social_engineering_score}/100 | "
                f"Tactics: {len(intent_output.tactics_identified)}"
            ),
        )
    )
    stages.append(
        StageTiming(
            stage="03B CROSS-CHECK",
            agent="verifier_agent",
            status="completed",
            duration_ms=verifier_ms,
            summary=(
                f"Artifact risk: {verifier_output.artifact_risk_score}/100 | "
                f"Handle: {verifier_output.handle_brand_alignment} | "
                f"Links: {verifier_output.link_and_network_risk}"
            ),
        )
    )

    # STAGE 04: EXPLAIN — advisor_agent
    t0 = time.perf_counter()
    advisor_context = {
        "extractor_output": extractor_output.model_dump(),
        "intent_analysis": intent_output.model_dump(),
        "verifier_analysis": verifier_output.model_dump(),
        "deterministic_telemetry": telemetry.model_dump(),
    }
    advisor_output = await _call_structured_agent(
        client,
        system_prompt=ADVISOR_SYSTEM_PROMPT,
        contents=[
            "Synthesize all signals into a calibrated final safety verdict:\n"
            + json.dumps(advisor_context, ensure_ascii=False, indent=2)
        ],
        response_model=AdvisorOutput,
    )
    t1 = time.perf_counter()
    stages.append(
        StageTiming(
            stage="04 EXPLAIN",
            agent="advisor_agent",
            status="completed",
            duration_ms=int((t1 - t0) * 1000),
            summary=(
                f"Verdict: {advisor_output.risk_level} ({advisor_output.risk_score}/100) -> "
                f"{advisor_output.primary_action}"
            ),
        )
    )

    total_ms = int((time.perf_counter() - pipeline_start) * 1000)

    return RakshakResponse(
        risk_level=advisor_output.risk_level,
        risk_score=advisor_output.risk_score,
        primary_action=advisor_output.primary_action,
        headline=advisor_output.headline,
        plain_language_summary=advisor_output.plain_language_summary,
        evidence=advisor_output.evidence,
        recommended_next_steps=advisor_output.recommended_next_steps,
        cyber_safety_guidance=advisor_output.cyber_safety_guidance,
        uncertainty_note=advisor_output.uncertainty_note,
        telemetry=telemetry,
        trace=AgentTrace(
            model=MODEL_NAME,
            total_duration_ms=total_ms,
            stages=stages,
            extractor=extractor_output,
            intent=intent_output,
            verifier=verifier_output,
        ),
    )

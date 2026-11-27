"""Pydantic v2 schemas for deterministic telemetry, agent stages, and final API response."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

RiskLevel = Literal["LOW", "MEDIUM", "HIGH"]
PrimaryAction = Literal["VERIFY_INDEPENDENTLY", "DO_NOT_PAY", "REPORT_AND_BLOCK"]
SeverityTag = Literal["INFO", "LOW", "MEDIUM", "HIGH"]
AgentSource = Literal[
    "telemetry",
    "extractor_agent",
    "intent_agent",
    "verifier_agent",
    "advisor_agent",
]


class UpiUriDetails(BaseModel):
    raw_uri: str
    pa: Optional[str] = None
    pn: Optional[str] = None
    am: Optional[str] = None
    cu: Optional[str] = None
    tn: Optional[str] = None
    mc: Optional[str] = None


class SafeBrowsingCheck(BaseModel):
    status: Literal["skipped", "clean", "threat_found", "error"]
    detail: str
    flagged_urls: list[str] = Field(default_factory=list)


class DohHostResult(BaseModel):
    hostname: str
    status: Literal["resolved", "nxdomain", "no_a_record", "error"]
    ip_addresses: list[str] = Field(default_factory=list)
    detail: str = ""


class DohCheck(BaseModel):
    status: Literal["skipped", "ok", "anomalies_found", "error"]
    detail: str
    hosts: list[DohHostResult] = Field(default_factory=list)


class ExternalUpiCheck(BaseModel):
    status: Literal["skipped", "ok", "flagged", "error"]
    detail: str
    risk_flag: Optional[str] = None


class DeterministicTelemetry(BaseModel):
    detected_vpas: list[str] = Field(default_factory=list)
    vpa_syntax_valid: Optional[bool] = None
    vpa_lure_keywords: list[str] = Field(default_factory=list)
    handle_mismatch_detected: bool = False
    urgency_signals: list[str] = Field(default_factory=list)
    pin_or_qr_trap_signals: list[str] = Field(default_factory=list)
    extracted_urls: list[str] = Field(default_factory=list)
    shortened_urls: list[str] = Field(default_factory=list)
    apk_links: list[str] = Field(default_factory=list)
    ip_literal_urls: list[str] = Field(default_factory=list)
    upi_uris: list[UpiUriDetails] = Field(default_factory=list)
    safe_browsing: SafeBrowsingCheck
    dns_doh: DohCheck
    external_upi_check: ExternalUpiCheck


class ExtractorOutput(BaseModel):
    input_modalities: list[str] = Field(
        description="Modalities inspected, e.g., text, upi_id, image."
    )
    transcribed_image_text: str = Field(
        description="Key text transcribed from screenshot/QR image, or empty string if no image."
    )
    payment_direction: Literal["PAY_OUT", "RECEIVE_IN", "COLLECT_REQUEST", "UNCLEAR"] = Field(
        description="Inferred payment direction requested or claimed."
    )
    claimed_entity: str = Field(
        description="Brand, merchant, utility, or person claimed in the request, or 'Unknown'."
    )
    claimed_purpose: str = Field(
        description="Short description of why payment/action is requested."
    )
    amount_inr: str = Field(
        description="Extracted INR amount if visible (e.g. '4850'), else 'Not specified'."
    )
    extracted_upi_handle: str = Field(
        description="Primary UPI VPA extracted across inputs/image, or 'None'."
    )
    extracted_urls: list[str] = Field(
        default_factory=list,
        description="All URLs visible in text or image.",
    )
    missing_or_unreadable_details: list[str] = Field(
        default_factory=list,
        description="Important details absent, blurred, or unverifiable.",
    )


class IntentAnalysis(BaseModel):
    social_engineering_score: int = Field(ge=0, le=100)
    urgency_or_coercion_detected: bool
    brand_or_kyc_impersonation_detected: bool
    pin_for_refund_or_qr_trap_detected: bool
    tactics_identified: list[str] = Field(default_factory=list)
    reasoning: str
    benign_context_notes: str = Field(
        description="Any coherent benign indicators that reduce scam likelihood."
    )


class VerifierAnalysis(BaseModel):
    artifact_risk_score: int = Field(ge=0, le=100)
    handle_brand_alignment: Literal[
        "COHERENT", "SUSPICIOUS_MISMATCH", "UNVERIFIABLE", "NO_HANDLE"
    ]
    link_and_network_risk: Literal["CLEAN", "SUSPICIOUS", "MALICIOUS", "NOT_APPLICABLE"]
    cross_modal_contradictions: list[str] = Field(default_factory=list)
    technical_findings: list[str] = Field(default_factory=list)
    reasoning: str


class EvidenceItem(BaseModel):
    tag: str = Field(description="Short category label.")
    source: AgentSource
    severity: SeverityTag
    detail: str


class AdvisorOutput(BaseModel):
    risk_level: RiskLevel
    risk_score: int = Field(ge=0, le=100)
    primary_action: PrimaryAction
    headline: str = Field(description="Concise 1-line verdict headline.")
    plain_language_summary: str = Field(
        description="Clear 2-4 sentence explanation written for an everyday Indian UPI user."
    )
    evidence: list[EvidenceItem] = Field(default_factory=list)
    recommended_next_steps: list[str] = Field(default_factory=list)
    cyber_safety_guidance: str = Field(
        description="India-specific safety guidance referencing Helpline 1930 and cybercrime.gov.in."
    )
    uncertainty_note: str = Field(
        description="Honest note on what could not be verified externally."
    )


class StageTiming(BaseModel):
    stage: str
    agent: str
    status: Literal["completed", "skipped", "error"]
    duration_ms: int
    summary: str


class AgentTrace(BaseModel):
    model: str
    total_duration_ms: int
    stages: list[StageTiming]
    extractor: ExtractorOutput
    intent: IntentAnalysis
    verifier: VerifierAnalysis


class RakshakResponse(BaseModel):
    risk_level: RiskLevel
    risk_score: int = Field(ge=0, le=100)
    primary_action: PrimaryAction
    headline: str
    plain_language_summary: str
    evidence: list[EvidenceItem]
    recommended_next_steps: list[str]
    cyber_safety_guidance: str
    uncertainty_note: str
    telemetry: DeterministicTelemetry
    trace: AgentTrace

"""Versioned volume review records, separate from model-owned conclusions."""
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field

def identity(): return uuid4().hex
def timestamp(): return datetime.now(timezone.utc).isoformat()
class Record(BaseModel):
    model_config = ConfigDict(extra='forbid')
class VolumeCandidate(Record):
    id: str = Field(default_factory=identity)
    key: str
    parent_id: str = ''
    text: str = Field(min_length=1)
    fingerprint: str
    source: Literal['manual','generated','revision','legacy'] = 'manual'
    advice: str = ''
    parameters: dict = Field(default_factory=dict)
    run_id: str = ''
    created_at: str = Field(default_factory=timestamp)
class Evidence(Record):
    source: str
    quote: str = Field(min_length=1)
class ReviewIssue(Record):
    type: Literal['planning','time','event','character','world','causality','handoff','coverage']
    severity: Literal['info','warning','error']
    explanation: str = Field(min_length=1)
    location: str = Field(min_length=1)
    evidence: list[Evidence] = Field(min_length=1)
    suggestion: str = Field(min_length=1)
    auto_fixable: bool = False
class ReviewDimensions(Record):
    planning: Literal['checked','insufficient']
    time: Literal['checked','insufficient']
    event: Literal['checked','insufficient']
    character: Literal['checked','insufficient']
    world: Literal['checked','insufficient']
    causality: Literal['checked','insufficient']
    handoff: Literal['checked','insufficient']
    coverage: Literal['checked','insufficient']
class ReviewOutput(Record):
    dimensions: ReviewDimensions
    issues: list[ReviewIssue]
    insufficient: list[str]
    summary: str = Field(min_length=1)
    demo: bool = False
class VolumeReviewReport(Record):
    id: str = Field(default_factory=identity)
    candidate_id: str
    key: str
    base_version: str
    dependencies: dict[str,str]
    input_hash: str
    coverage: dict
    output: ReviewOutput
    issue_ids: list[str]
    created_at: str = Field(default_factory=timestamp)
class IssueDisposition(Record):
    report_id: str
    issue_id: str
    decision: Literal['intentional','ignored']
    reason: str = Field(min_length=1)
    created_at: str = Field(default_factory=timestamp)
class VolumeReviewRun(Record):
    id: str = Field(default_factory=identity)
    key: str
    candidate_id: str = ''
    status: Literal['running','completed','failed','stopped','interrupted'] = 'running'
    step: str = 'check'
    rounds: int = 0
    calls: int = 0
    max_rounds: int = Field(default=2,ge=0,le=2)
    stop_reason: str = ''
    error: str = ''
    diagnostic: dict[str,str] = Field(default_factory=dict)
    created_at: str = Field(default_factory=timestamp)

"""Task and working-version records, never aliases of formal content."""
from typing import Literal
from pydantic import Field,model_validator
from models.review import Record,identity,timestamp

class TaskSpec(Record):
    volume: int = Field(ge=1)
    start: int = Field(ge=1)
    count: int = Field(default=3,ge=1,le=30)
    import_drafts: bool = False
    advice: str = ''
    chapter_advice: dict[int,str] = Field(default_factory=dict)
    target_words: int = Field(default=2000,ge=200,le=20000)
    max_rounds: int = Field(default=1,ge=0,le=2)
    max_calls: int = Field(default=100,ge=1)
    max_tokens: int = Field(default=1000000,ge=1)
    @model_validator(mode='after')
    def scope(self):
        if any(not self.start<=n<self.start+self.count for n in self.chapter_advice):raise ValueError('逐章建议超出任务范围')
        return self

class WorkingChapterVersion(Record):
    id: str = Field(default_factory=identity)
    number: int = Field(ge=1)
    parent_id: str = ''
    outline: str
    text: str
    fingerprint: str
    incomplete: bool = False
    source: Literal['generated','import','manual'] = 'generated'
    suggestions: dict = Field(default_factory=dict)
    created_at: str = Field(default_factory=timestamp)

class ModelCallRecord(Record):
    id: str = Field(default_factory=identity)
    step_key: str
    reserved_tokens: int = Field(ge=1)
    status: Literal['unknown','returned','error'] = 'unknown'
    usage: dict = Field(default_factory=dict)
    published: bool = False
    acknowledged: bool = False

class CreationTask(Record):
    id: str = Field(default_factory=identity)
    spec: TaskSpec
    status: Literal['queued','running','pausing','paused','completed','failed','cancelled'] = 'queued'
    reason: str = ''
    control: Literal['','pause','cancel'] = ''
    control_sequence: int = 0
    dependencies: dict[str,str]
    model_fingerprint: str = ''
    number: int
    step: str = 'outline'
    rounds: int = 0
    completed: list[int] = Field(default_factory=list)
    adopted: list[int] = Field(default_factory=list)
    imported_drafts: dict[int,str] = Field(default_factory=dict)
    outlines: dict[int,str] = Field(default_factory=dict)
    versions: dict[str,WorkingChapterVersion] = Field(default_factory=dict)
    active: dict[int,str] = Field(default_factory=dict)
    partial_versions: list[str] = Field(default_factory=list)
    reports: dict[int,dict] = Field(default_factory=dict)
    memories: dict[int,dict] = Field(default_factory=dict)
    checkpoints: dict[str,str] = Field(default_factory=dict)
    calls: list[ModelCallRecord] = Field(default_factory=list)
    promotions: list[dict] = Field(default_factory=list)
    spec_history: list[dict] = Field(default_factory=list)
    created_at: str = Field(default_factory=timestamp)

    @model_validator(mode='after')
    def references(self):
        if not self.spec.start<=self.number<=self.spec.start+self.spec.count:raise ValueError('任务游标越界')
        for numbers in (self.completed,self.adopted):
            if numbers!=list(range(self.spec.start,self.spec.start+len(numbers))):raise ValueError('工作完成和采用必须为连续前缀')
        for v in self.versions.values():
            if not self.spec.start<=v.number<self.spec.start+self.spec.count:raise ValueError('工作版本章节越界')
            seen={v.id};parent=v.parent_id
            while parent:
                if parent in seen or parent not in self.versions:raise ValueError('工作版本父链无效')
                seen.add(parent);parent=self.versions[parent].parent_id
        for n,id in self.active.items():
            if id not in self.versions or self.versions[id].number!=n:raise ValueError('工作版本引用无效')
        for n in self.completed:
            if n not in self.active or n not in self.memories or not self.memories[n].get('valid'):raise ValueError('完成章节缺少有效工作记忆')
            if self.memories[n]['body_hash']!=self.versions[self.active[n]].fingerprint:raise ValueError('工作记忆与正文指纹不匹配')
        if any(n not in self.completed for n in self.adopted):raise ValueError('采用映射不匹配')
        return self

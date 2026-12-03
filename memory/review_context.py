"""Full candidate and essential facts; no silent truncation of review references."""
from memory.context import encode
from memory.budget import ensure_budget
from models.review import ReviewOutput
from agent.review_policy import dependencies, fingerprint
from agent.status_reader import memory_rebuild_from

def build_review_context(state,key,text,*,validate=True):
    import re
    if not re.fullmatch(r'volume:[1-9]\d*',key):raise ValueError('无效分卷编号')
    sources = {k:d.approved for k,d in state.documents.items() if d.approved and (k in ('settings','main') or k.startswith('volume:')) and k != key}
    sources['book_plan'] = state.book_plan.approved
    sources.update({f'memory:{n}':encode(r.model_dump()) for n,r in state.memories.items()})
    missing = [k for k in ('settings','main') if not sources.get(k)]
    n=int(key.split(':')[1])
    if n>1 and not sources.get(f'volume:{n-1}'): missing.append(f'volume:{n-1}')
    if state.memory_status != 'synced' or memory_rebuild_from(state) is not None: missing.append('正式剧情记忆未同步或修订不匹配')
    # Old projects may omit a roadmap; report the limited planning coverage explicitly.
    if not sources['book_plan']: missing.append('全书分卷规划（无法检查各卷职责分配）')
    coverage = dict(missing=missing, source_ids=list(sources), dimensions=['planning','time','event','character','world','causality','handoff','coverage'], scope='完整提供候选及当前正式设定、相关正式分卷和已有正式记忆；没有未发送资料可供引用。')
    current=state.volume_candidates.get(state.current_volume_candidates.get(key,''))
    report=state.volume_reports.get(state.current_volume_reports.get(key,''))
    notes=[d.model_dump() for d in state.issue_dispositions if report and d.report_id==report.id and current and report.candidate_id==current.id]
    data=dict(key=key,candidate=text,sources=sources,coverage=coverage,advice=current.advice if current else '',author_notes=notes)
    context=encode(data)
    if validate: ensure_budget('volume_review',context,ReviewOutput)
    return context,dependencies(state,key),coverage,fingerprint(data)

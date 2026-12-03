"""Pure reference tracking and review/adoption decisions."""
import hashlib
import json
from models.review import VolumeCandidate

def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()

def dependencies(state, key):
    # Include the complete reference set, so new/deleted formal records invalidate too.
    values = {k:d.approved for k,d in state.documents.items() if d.approved and (k in ('settings','main') or k.startswith('volume:')) and k != key}
    values['book_plan'] = state.book_plan.approved
    values['memory'] = {str(n):r.model_dump() for n,r in state.memories.items()}
    values['memory_status'] = [state.memory_status, state.pending_from]
    values['project'] = state.project.model_dump(exclude={'updated_at','created_at'})
    return {k:fingerprint(v) for k,v in values.items()}

def register_candidate(state,key,text,source='manual',advice='',parameters=None,run_id=''):
    if not text.strip(): raise ValueError('分卷候选不能为空')
    previous = state.volume_candidates.get(state.current_volume_candidates.get(key,''))
    if previous and previous.text == text and previous.advice == advice and previous.parameters == (parameters or {}): return previous
    item = VolumeCandidate(key=key,text=text,fingerprint=fingerprint(text),parent_id=previous.id if previous else '',source=source,advice=advice,parameters=parameters or {},run_id=run_id)
    state.volume_candidates[item.id] = item
    state.current_volume_candidates[key] = item.id
    return item

def report_state(state,key,text=None):
    report = state.volume_reports.get(state.current_volume_reports.get(key,''))
    if not report: return '未检查'
    candidate = state.volume_candidates.get(report.candidate_id)
    current = state.documents.get(key)
    if not candidate or candidate.text != (text if text is not None else current.draft if current else ''): return '检查结果已过期'
    if state.current_volume_candidates.get(key) != candidate.id or dependencies(state,key) != report.dependencies: return '检查结果已过期'
    if report.output.demo or report.output.insufficient or 'insufficient' in report.output.dimensions.model_dump().values() or report.coverage.get('missing'): return '资料不足'
    handled = {d.issue_id for d in state.issue_dispositions if d.report_id == report.id}
    if any(i not in handled for i in report.issue_ids): return '存在待处理问题'
    if report.output.issues: return '问题已人工处理，待确认'
    return '未发现明显问题'

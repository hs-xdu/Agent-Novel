"""Bounded volume-only workflow with committed checkpoints, not a general task engine."""
import json
from uuid import uuid4
from models.review import VolumeReviewRun, VolumeReviewReport, ReviewOutput
from agent.review_policy import register_candidate, report_state, dependencies
from memory.review_context import build_review_context
from memory.context import encode
from memory.budget import ensure_budget
from storage.repository import ConflictError

class VolumeReviewWorkflow:
    def __init__(self, service): self.service=service

    async def run(self,pid,expected,key,text,max_rounds=2,progress=None,stop=None):
        service=self.service
        service._key(key)
        if not key.startswith('volume:') or not text.strip(): raise ValueError('请选择非空分卷候选')
        if not 0 <= max_rounds <= 2: raise ValueError('自动修订轮数必须为 0～2')
        # Shared repository gate covers distinct NovelService instances in desktop Jobs.
        from filelock import FileLock, Timeout
        gate=FileLock(str(service.repo.project_path(pid)/'.volume-review.lock'))
        try: gate.acquire(timeout=0)
        except Timeout: raise ValueError('该项目已有分卷验收任务') from None
        try:
            async with service.operation(pid):
                state=service.repo.load(pid)
                if state.version != expected: raise ConflictError('项目已更新，请重新加载')
                from models.domain import Document
                doc=state.documents.setdefault(key,Document())
                previous=state.volume_candidates.get(state.current_volume_candidates.get(key,''))
                candidate=register_candidate(state,key,text,source='manual',advice=previous.advice if previous else '',parameters=previous.parameters if previous else {})
                doc.draft=text
                run=VolumeReviewRun(key=key,candidate_id=candidate.id,max_rounds=max_rounds)
                state.volume_review_runs[run.id]=run
                state=service.repo.save(state,state.version)
                def checkpoint(step):
                    nonlocal state,run
                    run=state.volume_review_runs[run.id]; run.step=step
                    state=service.repo.save(state,state.version)
                    if progress: progress(f'{key}：{step} · 修订 {run.rounds}/{max_rounds} · 调用 {run.calls}')
                try:
                    while True:
                        run=state.volume_review_runs[run.id]
                        if stop and stop():
                            run.status='stopped';run.stop_reason='作者要求在步骤边界停止';break
                        candidate=state.volume_candidates[run.candidate_id]
                        checkpoint('检查候选')
                        context,refs,coverage,input_hash=build_review_context(state,key,candidate.text)
                        run=state.volume_review_runs[run.id];run.calls+=1
                        state=service.repo.save(state,state.version)
                        output=await service.writer.structured('volume_review',context,ReviewOutput)
                        output=ReviewOutput.model_validate(output.model_dump())
                        sources=json.loads(context)['sources']
                        for issue in output.issues:
                            if issue.location not in candidate.text: raise ValueError('问题位置不是候选原文，检查报告无效')
                            for evidence in issue.evidence:
                                if evidence.source not in sources or evidence.quote not in sources[evidence.source]: raise ValueError('检查依据无法与提供的原文核对')
                        report=VolumeReviewReport(candidate_id=candidate.id,key=key,base_version=state.version,dependencies=refs,input_hash=input_hash,coverage=coverage,output=output,issue_ids=[uuid4().hex for _ in output.issues])
                        state.volume_reports[report.id]=report;state.current_volume_reports[key]=report.id
                        state.planning_reviews[key]=output.summary
                        state=service.repo.save(state,state.version)
                        run=state.volume_review_runs[run.id]
                        status=report_state(state,key)
                        if status != '存在待处理问题': run.stop_reason=status;run.status='completed';break
                        safe=[i for i in output.issues if i.auto_fixable and i.type not in ('world','coverage')]
                        if len(safe)!=len(output.issues) or not safe: run.stop_reason='问题需要作者判断';run.status='completed';break
                        if run.rounds>=max_rounds:run.stop_reason='达到自动修订上限';run.status='completed';break
                        if stop and stop():run.stop_reason='作者要求在步骤边界停止';run.status='stopped';break
                        checkpoint('修订候选')
                        data=dict(candidate=candidate.text,advice=candidate.advice,parameters=candidate.parameters,sources=sources,issues=[i.model_dump() for i in safe],coverage=coverage)
                        request=encode(data);ensure_budget('volume_revision',request)
                        run=state.volume_review_runs[run.id];run.calls+=1;state=service.repo.save(state,state.version)
                        revised=await service.writer.text('volume_revision',request)
                        run=state.volume_review_runs[run.id]
                        if not revised.strip():raise ValueError('模型返回空修订候选')
                        if any(c.key==key and c.text==revised for c in state.volume_candidates.values()):run.status='completed';run.stop_reason='修订没有变化或重复历史候选';break
                        new=register_candidate(state,key,revised,'revision',candidate.advice,candidate.parameters,run.id)
                        state.documents[key].draft=revised
                        run=state.volume_review_runs[run.id];run.rounds+=1;run.candidate_id=new.id
                        state=service.repo.save(state,state.version)
                    state=service.repo.save(state,state.version)
                    return state
                except Exception as exc:
                    # Never overwrite external changes using stale task state.
                    current=service.repo.load(pid)
                    if current.version != state.version: raise ConflictError('项目在验收期间发生变化；已保存检查点保留，请重新加载') from exc
                    run=current.volume_review_runs[run.id];run.status='failed';run.error=str(exc)[:1000]
                    run.diagnostic=exc.diagnostic() if hasattr(exc,'diagnostic') else {'code':'review_validation','details':type(exc).__name__}
                    service.repo.save(current,current.version)
                    raise
        finally: gate.release()

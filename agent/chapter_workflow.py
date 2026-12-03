"""Recoverable, bounded chapter workflow over an isolated working branch."""
import asyncio
from models.creation import WorkingChapterVersion
from models.domain import Memory
from models.review import ReviewOutput
from memory.context import encode
from memory.working_context import working_context,task_dependencies
from agent.review_policy import fingerprint
from agent.creation_tasks import CreationTaskService
from agent.task_budget import TaskBudget
from agent.task_coordinator import TaskCoordinator,TaskPaused

class ChapterCreationWorkflow:
    def __init__(self,service):
        self.service=service;self.repo=service.repo;self.coordinator=TaskCoordinator(self.repo)
    async def run(self,pid,tid,progress=None,retry_unknown=False):
        lease=self.coordinator.lease(pid)
        writer=self.service.writer
        model=fingerprint({k:str(getattr(writer,k,'')) for k in ('model','base_url','api_mode','chapter_reasoning','memory_reasoning')})
        def update(change,check=True):
            def apply(state):
                task=state.creation_tasks[tid]
                if check and task_dependencies(state,task)!=task.dependencies:raise TaskPaused('正式依据变化，请确认重新绑定并复核工作内容')
                change(state,task)
            return self.coordinator.mutate(pid,apply)
        try:
            def start(state,task):
                if task.status=='cancelled':raise ValueError('任务已终止，请创建新任务')
                if task.status=='completed':return
                if task.model_fingerprint and task.model_fingerprint!=model:raise TaskPaused('模型配置变化，请明确确认后重新绑定')
                if any(not c.published and not c.acknowledged for c in task.calls) and not retry_unknown:raise TaskPaused('上次请求结果未知，可能重复收费；需明确确认重试')
                if retry_unknown:
                    for call in task.calls:
                        if not call.published:call.acknowledged=True
                task.status='running';task.control='';task.reason='';task.model_fingerprint=model
            update(start)
            while True:
                state=self.repo.load(pid);task=state.creation_tasks[tid]
                if task.status=='completed':return state
                if task.control or task.status=='cancelled':
                    def halt(s,t):
                        t.status='cancelled' if t.control=='cancel' or t.status=='cancelled' else 'paused';t.reason='作者请求停止后续步骤'
                    return update(halt,False)
                if task.number>=task.spec.start+task.spec.count:
                    return update(lambda s,t:setattr(t,'status','completed'))
                if task_dependencies(state,task)!=task.dependencies:raise TaskPaused('正式依据变化，需要重新绑定并复核')
                n=task.number;step=task.step
                if n in task.active and task.versions[task.active[n]].incomplete:raise TaskPaused('当前工作候选未完成，请先编辑补全')
                context=working_context(state,task,n)
                if step in ('review','revision','memory'):
                    version=task.versions[task.active[n]];context['body']=version.text
                if step in ('review','revision'):
                    context['sources']={k:encode(context[k]) if not isinstance(context[k],str) else context[k] for k in ('settings','main','volume','memory','character_states','foreshadowing','world_facts','advice','chapter_advice','previous_ending')}
                    context['sources']['body']=context['body']
                if step=='revision':context['issues']=task.reports[n]['output']['issues']
                kind={'outline':'working_outline','body':'working_body','review':'working_review','revision':'working_revision','memory':'working_memory'}[step]
                schema=ReviewOutput if step=='review' else Memory if step=='memory' else None
                request_data=dict(context)
                if step in ('review','revision'):
                    request_data={k:v for k,v in context.items() if k not in context['sources'] or k=='body'}
                    request_data['sources']={k:v for k,v in context['sources'].items() if k!='body'}
                    request_data['source_aliases']={'body':'body'}
                request=encode(request_data)
                key=f'{n}:{step}:{task.rounds}:'+fingerprint([context,task.dependencies,model])
                if progress:progress(f'第{n}章 · '+{'outline':'规划','body':'正文','review':'自检','revision':'修订','memory':'工作记忆'}[step]+f' · 完成 {len(task.completed)}/{task.spec.count} · 请求 {len(task.calls)}/{task.spec.max_calls}')
                budget=TaskBudget(self.coordinator,pid,tid,key)
                old=getattr(writer,'call_observer',None)
                physical=getattr(writer,'physical_observer_supported',False)
                if physical:writer.call_observer=budget
                receipt=None
                try:
                    reviewed=task.memories.get(n) if step=='memory' else None
                    if reviewed and reviewed.get('author_reviewed') and reviewed['body_hash']==task.versions[task.active[n]].fingerprint:
                        output=Memory.model_validate(reviewed['data'])
                    else:
                        if not physical:receipt=budget.before(kind,request,schema)
                        pending=asyncio.create_task(writer.structured(kind,request,schema) if schema else writer.text(kind,request))
                        try:
                            while not pending.done():
                                await asyncio.wait([pending],timeout=.2)
                                current=self.repo.load(pid).creation_tasks[tid]
                                if current.status=='cancelled' or current.control=='cancel':
                                    pending.cancel()
                                    try:await pending
                                    except asyncio.CancelledError:pass
                                    raise TaskPaused('已协作取消本地请求；服务端可能仍计费')
                            output=await pending
                        finally:
                            if not pending.done():
                                pending.cancel()
                                try:await pending
                                except asyncio.CancelledError:pass
                    if receipt:budget.after(receipt)
                finally:
                    if physical:writer.call_observer=old
                def commit(s,t):
                    if t.status=='cancelled' and step not in ('body','revision'):return
                    if step=='outline':
                        if not output.strip():raise ValueError('工作大纲不能为空')
                        t.outlines[n]=output;t.step='body'
                        imported=t.versions.get(t.active.get(n,''))
                        if imported and imported.source in ('import','manual'):
                            v=WorkingChapterVersion(number=n,parent_id=imported.id,outline=output,text=imported.text,fingerprint=imported.fingerprint,source=imported.source,suggestions=imported.suggestions)
                            t.versions[v.id]=v;t.active[n]=v.id;t.step='review'
                    elif step in ('body','revision'):
                        if not output.strip():raise ValueError('工作正文不能为空')
                        if step=='revision' and any(v.number==n and v.text==output for v in t.versions.values()):raise TaskPaused('修订无变化或重复，请人工处理')
                        v=WorkingChapterVersion(number=n,parent_id=t.active.get(n,''),outline=t.outlines[n],text=output,fingerprint=fingerprint(output),suggestions=dict(advice=t.spec.advice,chapter_advice=t.spec.chapter_advice.get(n,''),target_words=t.spec.target_words))
                        t.versions[v.id]=v;t.active[n]=v.id;t.step='review'
                        if step=='revision':t.rounds+=1
                    elif step=='review':
                        report=ReviewOutput.model_validate(output.model_dump())
                        for issue in report.issues:
                            if issue.location not in context['body']:raise ValueError('自检位置无法核对')
                            for e in issue.evidence:
                                if e.source not in context['sources'] or e.quote not in context['sources'][e.source]:raise ValueError('自检依据无法核对')
                        t.reports[n]=dict(body_hash=t.versions[t.active[n]].fingerprint,dependencies=t.dependencies,output=report.model_dump())
                        if report.insufficient or 'insufficient' in report.dimensions.model_dump().values():
                            t.status='paused';t.reason='自检资料不足，请处理后重试';t.step='review'
                        elif report.issues:
                            if t.rounds<t.spec.max_rounds and all(i.auto_fixable and i.type not in ('world','coverage') for i in report.issues):t.step='revision'
                            else:t.status='paused';t.reason='自检问题需要作者处理或达到修订上限'
                        else:t.step='memory'
                    elif step=='memory':
                        memory=Memory.model_validate(output.model_dump())
                        self.service._validate_memory(s,n,memory,[Memory.model_validate(m['data']) for i,m in t.memories.items() if i<n])
                        if memory.conflicts:
                            t.status='paused';t.reason='工作记忆存在冲突，请编辑正文或记忆候选后重试'
                            t.memories[n]=dict(body_hash=t.versions[t.active[n]].fingerprint,parent_hash=CreationTaskService.parent_hash(s,t,n),data=memory.model_dump(),valid=False)
                        else:
                            t.memories[n]=dict(body_hash=t.versions[t.active[n]].fingerprint,parent_hash=CreationTaskService.parent_hash(s,t,n),data=memory.model_dump(),valid=True,author_reason=t.memories.get(n,{}).get('author_reason',''))
                            if n not in t.completed:t.completed.append(n)
                            t.number=n+1;t.step='outline';t.rounds=0
                    t.checkpoints[key]=t.active.get(n,'outline')
                    for call in t.calls:
                        if call.step_key==key:call.published=True
                result=update(commit)
                if result.creation_tasks[tid].status in ('paused','cancelled'):return result
        except TaskPaused as exc:
            def pause(s,t):
                if t.status!='cancelled':t.status='paused';t.reason=str(exc)
            return update(pause,False)
        except Exception as exc:
            from llm.errors import IncompleteGeneration
            if isinstance(exc,IncompleteGeneration) and exc.partial_text.strip():
                def save_partial(s,t):
                    v=WorkingChapterVersion(number=t.number,parent_id=t.active.get(t.number,''),outline=t.outlines.get(t.number,''),text=exc.partial_text,fingerprint=fingerprint(exc.partial_text),incomplete=True)
                    t.versions[v.id]=v;t.partial_versions.append(v.id);t.checkpoints[key]=v.id
                    for call in t.calls:
                        if call.step_key==key:call.published=True
                update(save_partial,False)
            if getattr(exc,'code','')=='budget':
                return update(lambda s,t:(setattr(t,'status','paused'),setattr(t,'reason',str(exc))),False)
            def fail(s,t):
                if t.status!='cancelled':t.status='failed';t.reason=str(exc)[:1000]
            update(fail,False)
            raise
        finally:lease.release()

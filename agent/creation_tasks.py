"""Public task operations and atomic promotion of a continuous prefix."""
from filelock import FileLock,Timeout
from models.creation import CreationTask,TaskSpec,WorkingChapterVersion
from models.domain import Chapter,Document,Memory,MemoryRecord
from agent.review_policy import fingerprint
from agent.status_reader import memory_rebuild_from
from agent.task_coordinator import TaskCoordinator
from memory.working_context import task_dependencies

from functools import wraps

def idle_mutation(function):
    @wraps(function)
    def execute(self,pid,*args,**kwargs):
        lease=self.coordinator.lease(pid)
        try:return function(self,pid,*args,**kwargs)
        finally:lease.release()
    return execute

class CreationTaskService:
    def __init__(self,service):self.service=service;self.repo=service.repo;self.coordinator=TaskCoordinator(self.repo)

    def create(self,pid,expected,spec):
        spec=TaskSpec.model_validate(spec)
        def change(state):
            if state.version!=expected:raise ValueError('项目已更新，请重新加载')
            if state.memory_status!='synced' or memory_rebuild_from(state) is not None:raise ValueError('请先同步正式记忆')
            for key in ('settings','main',f'volume:{spec.volume}'):
                if not state.documents.get(key) or not state.documents[key].approved:raise ValueError('请先确认正式上级资料：'+key)
            for n in range(1,spec.start):
                if n not in state.chapters or not state.chapters[n].final:raise ValueError('起点前必须是连续正式章节')
            for n in range(spec.start,spec.start+spec.count):
                c=state.chapters.get(n)
                if c and (c.final or (c.draft and not spec.import_drafts) or c.volume!=spec.volume):raise ValueError('范围内已有正文或属于其他分卷；请先处理，不能覆盖')
            for task in state.creation_tasks.values():
                if task.status in ('queued','running','pausing'):raise ValueError('请先暂停已有任务')
                if task.status!='cancelled' and set(range(spec.start,spec.start+spec.count)) & (set(range(task.spec.start,task.spec.start+task.spec.count))-set(task.adopted)):raise ValueError('章节范围已被工作分支预留')
            task=CreationTask(spec=spec,dependencies={},number=spec.start,spec_history=[spec.model_dump()])
            for n in range(spec.start,spec.start+spec.count):
                c=state.chapters.get(n)
                if c and c.draft:
                    outline=state.documents.get(f'outline:{n}',Document())
                    task.outlines[n]=outline.approved or outline.draft
                    version=WorkingChapterVersion(number=n,outline=task.outlines[n],text=c.draft,fingerprint=fingerprint(c.draft),source='import')
                    task.versions[version.id]=version;task.active[n]=version.id;task.imported_drafts[n]=c.draft
            if spec.start in task.active and task.outlines[spec.start]:task.step='review'
            task.dependencies=task_dependencies(state,task);state.creation_tasks[task.id]=task
        lease=self.coordinator.lease(pid)
        try:return self.coordinator.mutate(pid,change)
        finally:lease.release()

    def control(self,pid,tid,command):return self.coordinator.control(pid,tid,command)

    @idle_mutation
    def edit(self,pid,expected,tid,number,text,candidate_id=None):
        def change(state):
            task=state.creation_tasks[tid]
            if state.version!=expected:raise ValueError('项目已更新')
            if task.status in ('running','pausing','queued','cancelled'):raise ValueError('请先暂停任务；已终止任务需复制到新任务')
            if number in task.adopted:raise ValueError('已采用章节不能通过工作编辑覆盖')
            old=task.versions[candidate_id or task.active[number]]
            if old.number!=number:raise ValueError('候选章节不匹配')
            version=WorkingChapterVersion(number=number,parent_id=old.id,outline=old.outline,text=text,fingerprint=fingerprint(text),source='manual',suggestions=old.suggestions,incomplete=old.incomplete and text==old.text)
            task.versions[version.id]=version;task.active[number]=version.id
            task.completed=[n for n in task.completed if n<number]
            task.memories={n:m for n,m in task.memories.items() if n<number}
            task.reports={n:r for n,r in task.reports.items() if n<number}
            task.number=task.spec.start+len(task.completed);task.step='review' if task.number in task.active else 'outline';task.rounds=0;task.status='paused';task.reason='正文已修改，本章及后续工作记忆/章节需要复核'
            task.control=''
        return self.coordinator.mutate(pid,change)

    @idle_mutation
    def extend_budget(self,pid,tid,calls,tokens):
        def change(state):
            task=state.creation_tasks[tid]
            if task.status not in ('paused','failed'):raise ValueError('请先暂停任务')
            if calls<task.spec.max_calls or tokens<task.spec.max_tokens:raise ValueError('追加预算不得低于原限制')
            task.spec.max_calls=calls;task.spec.max_tokens=tokens
        return self.coordinator.mutate(pid,change)

    @idle_mutation
    def update_advice(self,pid,tid,advice,chapter_advice):
        def change(state):
            task=state.creation_tasks[tid]
            if task.status not in ('paused','failed'):raise ValueError('请先暂停任务')
            for n in task.completed:
                if chapter_advice.get(n,'')!=task.spec.chapter_advice.get(n,''):raise ValueError('已完成章节的指定建议需先从该章编辑重建')
            task.spec=TaskSpec.model_validate({**task.spec.model_dump(),'advice':advice,'chapter_advice':chapter_advice})
            task.spec_history.append(task.spec.model_dump())
            if task.number in task.active:
                task.step='review';task.reports.pop(task.number,None);task.memories.pop(task.number,None)
            else:
                task.outlines.pop(task.number,None);task.step='outline'
            task.reason='建议已更新，从当前未完成章节应用'
        return self.coordinator.mutate(pid,change)

    @idle_mutation
    def accept_chapter_report(self,pid,tid,number,reason):
        def change(state):
            task=state.creation_tasks[tid]
            if task.status!='paused' or task.step!='review':raise ValueError('当前没有待处理自检报告')
            report=task.reports[number]
            if not reason.strip():raise ValueError('请填写作者判断理由')
            if task.dependencies!=task_dependencies(state,task) or report['body_hash']!=task.versions[task.active[number]].fingerprint:raise ValueError('报告已过期')
            if report['output']['insufficient'] or 'insufficient' in report['output']['dimensions'].values():raise ValueError('资料不足不能通过忽略问题变为有效报告')
            report['author_reason']=reason;task.step='memory';task.reason='作者说明有意安排，继续工作记忆提取'
        return self.coordinator.mutate(pid,change)

    @idle_mutation
    def review_memory(self,pid,tid,number,reason):
        def change(state):
            task=state.creation_tasks[tid]
            if task.status!='paused' or task.step!='memory':raise ValueError('当前不是待处理工作记忆')
            if not reason.strip():raise ValueError('必须说明人工处理理由')
            record=task.memories[number]
            if record['body_hash']!=task.versions[task.active[number]].fingerprint:raise ValueError('正文已变化，请重新提取记忆')
            record['data']['conflicts']=[]
            record['author_reason']=reason;record['author_reviewed']=True
        return self.coordinator.mutate(pid,change)

    @idle_mutation
    def rebind(self,pid,tid,model_fingerprint=''):
        def change(state):
            task=state.creation_tasks[tid]
            if task.status in ('running','pausing','queued','cancelled'):raise ValueError('请先暂停任务；已终止任务需复制到新任务')
            if state.memory_status!='synced' or memory_rebuild_from(state) is not None:raise ValueError('请先同步正式记忆再重新绑定')
            task.dependencies=task_dependencies(state,task);task.model_fingerprint=model_fingerprint
            n=task.spec.start+len(task.adopted)
            task.completed=list(task.adopted);task.memories={i:m for i,m in task.memories.items() if i in task.adopted}
            task.reports={i:r for i,r in task.reports.items() if i in task.adopted}
            task.number=n;task.step='review' if n in task.active else 'outline';task.rounds=0
            task.control='';task.status='paused';task.reason='作者重新绑定依据，未采用后缀需要复核'
        return self.coordinator.mutate(pid,change)

    @idle_mutation
    def adopt(self,pid,expected,tid,numbers):
        def change(state):
            task=state.creation_tasks[tid]
            if state.version!=expected:raise ValueError('项目已更新')
            if task.status in ('running','pausing','queued','cancelled'):raise ValueError('请先暂停任务；已终止任务需复制到新任务')
            if task.dependencies!=task_dependencies(state,task):raise ValueError('正式依据变化，请重新绑定并重建工作分支')
            first=task.spec.start+len(task.adopted)
            if not numbers or numbers!=list(range(first,first+len(numbers))):raise ValueError('只能按连续前缀分批采用')
            for n in numbers:
                if n not in task.completed:raise ValueError('工作章节或记忆未就绪')
                if n>1 and (n-1 not in state.chapters or not state.chapters[n-1].final):raise ValueError('不能跳过前章采用')
                version=task.versions[task.active[n]];memory=task.memories[n]
                if version.incomplete or memory['body_hash']!=version.fingerprint or memory['parent_hash']!=self.parent_hash(state,task,n):raise ValueError('工作正文或记忆依赖失效')
                if task.reports[n]['body_hash']!=version.fingerprint:raise ValueError('检查报告已过期')
                c=state.chapters.get(n)
                if c and (c.final or (c.draft and c.draft!=task.imported_drafts.get(n))):raise ValueError('不能覆盖已有正式正文或后来修改的手工草稿')
                data=Memory.model_validate(memory['data']);self.service._validate_memory(state,n,data)
                if data.conflicts:raise ValueError('工作记忆存在冲突')
                revision=(c.revision if c else 0)+1
                state.chapters[n]=Chapter(number=n,volume=task.spec.volume,draft=version.text,final=version.text,revision=revision,status='final')
                state.documents[f'outline:{n}']=Document(draft=version.outline,approved=version.outline)
                state.memories[n]=MemoryRecord(chapter=n,revision=revision,data=data)
                task.adopted.append(n)
                task.promotions.append(dict(number=n,version_id=version.id,revision=revision))
            state.memory_status='synced';state.pending_from=None
        return self.coordinator.mutate(pid,change)

    @staticmethod
    def parent_hash(state,task,n):
        if n==1:return fingerprint('start')
        if n-1>=task.spec.start:
            previous=task.versions[task.active[n-1]]
            record=task.memories.get(n-1)
            if not record or record['body_hash']!=previous.fingerprint:raise ValueError('前章工作记忆无效')
            # If promoted, prove equivalence rather than adding the memory twice.
            if n-1 in task.adopted:
                formal=state.chapters[n-1]
                if formal.final!=previous.text or state.memories[n-1].data.model_dump()!=record['data']:raise ValueError('已采用前缀发生变化')
            return fingerprint([previous.text,record['data']])
        return fingerprint([state.chapters[n-1].final,state.memories[n-1].data.model_dump()])

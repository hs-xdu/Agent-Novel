import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from uuid import uuid4

from llm.client import Writer
from memory.context import build_context, build_memory_context, encode, search
from memory.planning import build_planning_context
from models.domain import Chapter, Document, Memory, MemoryRecord, Project, Settings, State, OutlinePreferences, ChapterPlan
from storage.repository import Repository, ConflictError
from agent.status_reader import memory_rebuild_from
from agent.review_policy import register_candidate, report_state
from agent.task_coordinator import guard_manual
from models.review import IssueDisposition
from llm.errors import IncompleteGeneration
from models.domain import IncompleteDraft

log = logging.getLogger(__name__)


class NovelService:
    def __init__(self, repository: Repository, writer: Writer):
        self.repo, self.writer = repository, writer
        self.locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def operation(self, pid):
        from filelock import FileLock,Timeout
        lock = self.locks.setdefault(pid, asyncio.Lock())
        if lock.locked(): raise ValueError('该项目有任务正在进行，请等待完成')
        lease=FileLock(str(self.repo.project_path(pid)/'.project-operation.lock'))
        try:lease.acquire(timeout=0)
        except Timeout:raise ValueError('该项目有任务正在进行，请等待完成') from None
        try:
            async with lock:
                guard_manual(self.repo.load(pid))
                yield
        finally:lease.release()

    def _editable(self, pid, expected):
        from filelock import FileLock,Timeout
        lease=FileLock(str(self.repo.project_path(pid)/'.project-operation.lock'))
        try:lease.acquire(timeout=0)
        except Timeout:raise ValueError('该项目有任务正在进行，请等待完成') from None
        lease.release()
        if self.locks.get(pid) and self.locks[pid].locked():
            raise ValueError('该项目有任务正在进行，请稍后保存')
        state = self.repo.load(pid)
        if state.version != expected:
            raise ConflictError('项目已更新，请重新加载')
        guard_manual(state)
        return state

    def update_project(self, pid, expected, values):
        state = self._editable(pid, expected)
        immutable = {'project_id', 'created_at', 'updated_at'}
        state.project = Project.model_validate({**state.project.model_dump(), **{k: v for k, v in values.items() if k not in immutable}})
        return self.repo.save(state, expected)

    @staticmethod
    def _key(key):
        if not re.fullmatch(r'settings|main|(?:volume|outline):[1-9]\d*', key):
            raise ValueError('文档编号无效')

    def save_document(self, pid, expected, key, text, approve=False, adoption_reason=""):
        self._key(key)
        if not text.strip():
            raise ValueError('内容不能为空')
        if key == 'settings':
            text = Settings.model_validate_json(text).model_dump_json(indent=2)
        state = self._editable(pid, expected)
        if key.startswith('outline:'):guard_manual(state,int(key.split(':')[1]))
        doc = state.documents.setdefault(key, Document())
        if text != doc.draft: state.planning_reviews.pop(key, None)
        if key.startswith('volume:'):
            previous=state.volume_candidates.get(state.current_volume_candidates.get(key,''))
            candidate=register_candidate(state,key,text,advice=previous.advice if previous else '',parameters=previous.parameters if previous else {})
            if approve:
                status=report_state(state,key,text)
                # Historical callers retain explicit manual adoption; UI uses the guarded API below.
                state.volume_adoptions[key]=dict(candidate_id=candidate.id,report_id=state.current_volume_reports.get(key,''),reason=adoption_reason or '通过原有手动确认入口采用，非 AI 验收通过',review_status=status)
        changed = approve and text != doc.approved
        doc.draft = text
        if approve:
            doc.approved = text
        if changed and (key in ('settings','main') or key.startswith('volume:')):
            affected = int(key.split(':')[1]) if key.startswith('volume:') else 1
            state.planning_review_from = min(state.planning_review_from or affected, affected)
            state.planning_reviews.clear()
        if changed and key == 'settings' and any(c.final for c in state.chapters.values()):
            state.pending_from = min(n for n, c in state.chapters.items() if c.final)
            state.memory_status = 'pending'
            state.memory_candidates.clear()
            state.review_from = state.pending_from
        return self.repo.save(state, expected)

    def save_book_plan(self, pid, expected, text, approve=False):
        if not text.strip(): raise ValueError('请先填写或生成分卷规划表')
        state = self._editable(pid, expected)
        state.book_plan.draft = text
        if approve and text != state.book_plan.approved:
            state.book_plan.approved = text
            state.planning_review_from = 1
            state.planning_reviews.clear()
        return self.repo.save(state, expected)

    def acknowledge_planning_review(self, pid, expected):
        state = self._editable(pid, expected)
        state.planning_review_from = None
        return self.repo.save(state, expected)

    @staticmethod
    def planning_context(state):
        return build_planning_context(state)

    async def generate_book_plan(self, pid, expected):
        async with self.operation(pid):
            state = self.repo.load(pid)
            if state.version != expected: raise ConflictError('项目已更新，请重新加载')
            if not state.documents.get('main') or not state.documents['main'].approved:
                raise ValueError('请先确认全书大纲，再规划各卷职责')
            state.book_plan.draft = await self.writer.text('roadmap', encode(self.planning_context(state)))
            return self.repo.save(state, expected)

    async def audit_volume(self, pid, expected, key, text):
        self._key(key)
        if not key.startswith('volume:') or not text.strip(): raise ValueError('请先选择分卷并填写候选大纲')
        async with self.operation(pid):
            state = self.repo.load(pid)
            if state.version != expected: raise ConflictError('项目已更新，请重新加载')
            data = build_planning_context(state,'audit',dict(key=key,candidate=text))
            report = await self.writer.text('audit', encode(data))
            state.documents.setdefault(key, Document()).draft = text
            state.planning_reviews[key] = report
            return self.repo.save(state, expected)

    async def review_volume(self,pid,expected,key,text,max_rounds=2,progress=None,stop=None):
        from agent.volume_review import VolumeReviewWorkflow
        return await VolumeReviewWorkflow(self).run(pid,expected,key,text,max_rounds,progress,stop)

    def dispose_volume_issue(self,pid,expected,report_id,issue_id,decision,reason):
        state=self._editable(pid,expected)
        report=state.volume_reports.get(report_id)
        if not report or issue_id not in report.issue_ids or state.current_volume_reports.get(report.key)!=report_id: raise ValueError('问题与当前报告不匹配')
        if report_state(state,report.key)=='检查结果已过期': raise ValueError('报告已过期，请先重新检查')
        if not reason.strip():raise ValueError('请填写处理理由')
        state.issue_dispositions.append(IssueDisposition(report_id=report_id,issue_id=issue_id,decision=decision,reason=reason.strip()))
        return self.repo.save(state,expected)

    def approve_volume(self,pid,expected,key,text,reason=''):
        state=self._editable(pid,expected)
        status=report_state(state,key,text)
        if status!='未发现明显问题' and not reason.strip():raise ValueError('请填写人工采用理由；当前状态：'+status)
        return self.save_document(pid,expected,key,text,True,reason)

    async def generate_document(self, pid, expected, key, idea='', target_words=None, detail=None):
        self._key(key)
        async with self.operation(pid):
            state = self.repo.load(pid)
            if state.version != expected:
                raise ConflictError('项目已更新，请重新加载')
            task = key.split(':')[0]
            task = 'outline' if task == 'outline' else task
            parents = [] if task == 'settings' else ['settings']
            if task in ('volume', 'outline'):
                parents.append('main')
            if task == 'outline':
                number=int(key.split(':')[1])
                guard_manual(state,number)
                chapter = state.chapters.get(number)
                if not chapter:
                    previous=[c for n,c in state.chapters.items() if n<number]
                    volume=max(previous,key=lambda c:c.number).volume if previous else 1
                    chapter=Chapter(number=number,volume=volume)
                    state.chapters[number]=chapter
                if (state.memory_status!='synced' or memory_rebuild_from(state) is not None):
                    raise ValueError('正文已保存，但记忆尚未同步；请先重试整理记忆，再生成下一章大纲')
                parents.append(f'volume:{chapter.volume}')
            if any(not state.documents.get(k) or not state.documents[k].approved for k in parents):
                raise ValueError('请先确认上级设定和大纲')
            data = dict(project=state.project.model_dump(), key=key, request=idea,
                                  parents={k: state.documents[k].approved for k in parents},
                                  existing=state.documents.get(key, Document()).approved)
            if task=='outline':
                data['chapter_goal']=state.chapter_goals.get(number,'')
                data['previous_chapters']=[dict(number=n,summary=m.data.summary) for n,m in sorted(state.memories.items()) if n<number][-3:]
                previous=state.chapters.get(number-1)
                data['previous_ending']=previous.final[-1000:] if previous else ''
            if task != 'settings':
                previous = state.outline_preferences.get(key, OutlinePreferences.for_kind(task))
                preference = OutlinePreferences(target_words=target_words if target_words is not None else previous.target_words,
                                                detail=detail if detail is not None else previous.detail)
                data['outline_preferences'] = preference.model_dump()
                data['scope_guidance'] = {
                    'main':'仅写主题、故事主线、主角成长、关键转折和结局。不要逐章展开，也不要写正文或对话。具体事件安排留给分卷和章节大纲。',
                    'volume':'只规划当前分卷的目标、主要事件、人物发展与阶段结局。不要写正文，细节留给章节大纲。',
                    'outline':'只规划当前一章的目标、事件顺序、参与人物、冲突和结尾悬念，不扩写成正文。',
                }[task]
                state.outline_preferences[key] = preference
            if task=='volume':
                extra={k:v for k,v in data.items() if k not in ('project','parents','existing')}
                extra['scope_rule']='承接前卷终点，不重置人物成长；当前卷重写为替代候选。正式当前卷已包含在 parents 中。'
                data=build_planning_context(state,'volume',extra)
            context = encode(data)
            result = (await self.writer.structured(task, context, Settings)).model_dump_json(indent=2) if task == 'settings' else await self.writer.text(task, context)
            state.planning_reviews.pop(key, None)
            state.documents.setdefault(key, Document()).draft = result
            if task=='volume': register_candidate(state,key,result,'generated',idea,dict(target_words=preference.target_words,detail=preference.detail))
            return self.repo.save(state, expected)

    def begin_chapter(self,pid,expected,volume=None):
        state=self._editable(pid,expected)
        n=1
        while n in state.chapters and state.chapters[n].final: n+=1
        if n in state.chapters: return state,n
        guard_manual(state,n)
        chosen=volume or (state.chapters[n-1].volume if n>1 else 1)
        missing=[label for key,label in [('settings','基础设定'),('main','全书大纲'),(f'volume:{chosen}',f'第{chosen}卷大纲')] if not state.documents.get(key) or not state.documents[key].approved]
        if missing: raise ValueError('请先到“设定与大纲”确认：'+'、'.join(missing))
        state.chapters[n]=Chapter(number=n,volume=chosen)
        return self.repo.save(state,expected),n

    async def propose_chapters(self,pid,expected,volume,count=5):
        if not 1<=count<=30: raise ValueError('每次规划 1～30 章')
        async with self.operation(pid):
            state=self.repo.load(pid)
            if state.version!=expected: raise ConflictError('项目已更新，请重新加载')
            parents=['settings','main',f'volume:{volume}']
            if any(not state.documents.get(k) or not state.documents[k].approved for k in parents): raise ValueError('请先确认基础设定、全书和本卷大纲')
            first=max(state.chapters,default=0)+1
            plan=await self.writer.structured('plan',encode(dict(first_number=first,count=count,parents={k:state.documents[k].approved for k in parents})),ChapterPlan)
            if [c.number for c in plan.chapters]!=list(range(first,first+count)): raise ValueError('章节清单编号不连续或数量不符，请重新生成')
            state.volume_plan_candidates[volume]=plan
            return self.repo.save(state,expected)

    def accept_chapters(self,pid,expected,volume,text):
        state=self._editable(pid,expected); plan=ChapterPlan.model_validate_json(text)
        numbers=[c.number for c in plan.chapters]; first=max(state.chapters,default=0)+1
        if numbers!=list(range(first,first+len(numbers))): raise ValueError('章节清单必须从下一空编号开始连续排列，不能覆盖已有章节')
        if not state.documents.get(f'volume:{volume}') or not state.documents[f'volume:{volume}'].approved: raise ValueError('请先确认本卷大纲')
        for item in plan.chapters:
            guard_manual(state,item.number)
            state.chapters[item.number]=Chapter(number=item.number,volume=volume,title=item.title)
            state.chapter_goals[item.number]=item.goal
        state.volume_plan_candidates.pop(volume,None)
        return self.repo.save(state,expected)

    def save_chapter(self, pid, expected, number, title, volume, body):
        state = self._editable(pid, expected)
        guard_manual(state,number)
        chapter = state.chapters.setdefault(number, Chapter(number=number))
        if chapter.draft!=body:chapter.draft_incomplete=False
        chapter.title, chapter.volume, chapter.draft = title, volume, body
        Chapter.model_validate(chapter.model_dump())
        return self.repo.save(state, expected)

    async def generate_chapter(self, pid, expected, number, extra='', target=None):
        async with self.operation(pid):
            state = self.repo.load(pid)
            guard_manual(state,number)
            if state.version != expected:
                raise ConflictError('项目已更新，请重新加载')
            if state.memory_status != 'synced' or memory_rebuild_from(state) is not None:
                raise ValueError('请先完成记忆同步，再生成章节')
            if any(n not in state.chapters or not state.chapters[n].final for n in range(1, number)):
                raise ValueError('请先按顺序定稿前面的章节')
            context = build_context(state, number, extra, target)
            try:
                result = await self.writer.text('chapter', context)
            except IncompleteGeneration as exc:
                if exc.partial_text.strip():
                    state.incomplete_chapters.setdefault(number,[]).append(IncompleteDraft(text=exc.partial_text,diagnostic=exc.diagnostic()))
                    self.repo.save(state,expected)
                raise
            state.chapters[number].draft = result
            state.chapters[number].draft_incomplete=False
            return self.repo.save(state, expected)

    def adopt_incomplete(self,pid,expected,number,candidate_id):
        state=self._editable(pid,expected)
        item=next((c for c in state.incomplete_chapters.get(number,[]) if c.candidate_id==candidate_id),None)
        if not item:raise ValueError('未找到未完成候选，请重新加载')
        state.chapters[number].draft=item.text
        state.chapters[number].draft_incomplete=True
        return self.repo.save(state,expected)

    async def rewrite(self, pid, expected, number, body, start, end, instruction):
        async with self.operation(pid):
            state = self.repo.load(pid)
            if state.version != expected:
                raise ConflictError('项目已更新，请重新加载')
            if not 0 <= start < end <= len(body):
                raise ValueError('请在正文编辑器中选择需要修改的段落')
            context = json.loads(build_context(state, number, instruction))
            context.update(selected=body[start:end], before=body[max(0, start - 1000):start], after=body[end:end + 1000])
            replacement = await self.writer.text('rewrite', encode(context))
            return replacement

    @staticmethod
    def apply_rewrite(current, original, start, end, replacement):
        if current != original:
            raise ConflictError('正文已变化，请重新选择段落生成修改建议')
        return current[:start] + replacement + current[end:]

    async def finalize(self, pid, expected, number):
        async with self.operation(pid):
            state = self.repo.load(pid)
            if state.version != expected:
                raise ConflictError('项目已更新，请重新加载')
            guard_manual(state,number)
            chapter = state.chapters[number]
            if chapter.draft_incomplete:raise ValueError('此草稿来自未完成候选，请先补全并编辑正文，再确认定稿。')
            if not chapter.draft.strip():
                raise ValueError('请先保存非空章节草稿')
            build_context(state, number)
            if any(n not in state.chapters or not state.chapters[n].final for n in range(1, number)):
                raise ValueError('请先按顺序定稿前面的章节')
            if chapter.final != chapter.draft:
                had_final = bool(chapter.final)
                chapter.final = chapter.draft
                chapter.revision += 1
                chapter.status = 'final'
                state.pending_from = min(state.pending_from or number, number)
                state.memory_status = 'pending'
                state.operation_id = uuid4().hex
                state.memory_candidates = {n: m for n, m in state.memory_candidates.items() if n < number}
                if had_final and any(n > number and c.final for n, c in state.chapters.items()):
                    state.review_from = number + 1
                state = self.repo.save(state, expected)
            if state.memory_status != 'synced' or memory_rebuild_from(state) is not None:
                await self._sync(state)
            return self.repo.load(pid)

    async def retry_memory(self, pid):
        async with self.operation(pid):
            return await self._sync(self.repo.load(pid))

    def _validate_memory(self, state, number, data, prior_memories=()):
        settings = Settings.model_validate_json(state.documents['settings'].approved)
        ids = {c.character_id for c in settings.characters}
        for memory in prior_memories: ids.update(c.character_id for c in memory.characters)
        for n, record in state.memories.items():
            if n < number:
                ids.update(c.character_id for c in record.data.characters)
        ids.update(c.character_id for c in data.characters)
        if any(r not in ids for c in data.characters for r in c.relationships):
            raise ValueError('记忆中存在无效人物关系引用')
        person_ids = [c.character_id for c in data.characters]
        clue_ids = [c.clue_id for c in data.foreshadowing]
        if len(set(person_ids)) != len(person_ids) or len(set(clue_ids)) != len(clue_ids):
            raise ValueError('记忆中的人物或伏笔 ID 重复')
        names = {c.character_id: c.name for c in settings.characters}
        if any(c.character_id in names and names[c.character_id] != c.name for c in data.characters):
            raise ValueError('记忆人物 ID 与正式设定姓名不一致')

    async def _sync(self, state):
        pid = state.project.project_id
        if state.memory_status == 'synced':
            start = memory_rebuild_from(state)
            if start is None: return state
            state.pending_from = min(state.pending_from or start, start)
            state.memory_candidates = {n:m for n,m in state.memory_candidates.items() if n < state.pending_from}
        start = state.pending_from or 1
        state.memory_status = 'updating'
        state.memory_error = ''
        state.memory_diagnostic = {}
        state = self.repo.save(state, state.version)
        try:
            for n, chapter in sorted(state.chapters.items()):
                if n < start or not chapter.final:
                    continue
                candidate = state.memory_candidates.get(n)
                if candidate is None:
                    context = build_memory_context(state,n)
                    candidate = await self.writer.structured('memory', context, Memory)
                    state.memory_candidates[n] = candidate
                    state = self.repo.save(state, state.version)
                self._validate_memory(state, n, candidate)
                if candidate.conflicts:
                    raise ValueError('发现设定冲突：' + '；'.join(candidate.conflicts) + '。请在小说记忆中审阅候选')
                state.memories[n] = MemoryRecord(chapter=n, revision=chapter.revision, data=candidate)
                state.memory_candidates.pop(n, None)
                state.pending_from = n + 1
                state = self.repo.save(state, state.version)
            state.memory_status, state.pending_from, state.memory_error = 'synced', None, ''
            state = self.repo.save(state, state.version)
        except Exception as exc:
            # 再读取已发布版本，避免存储故障时覆盖更新。
            state = self.repo.load(pid)
            state.memory_status = 'failed'
            state.memory_error = str(exc)[:1000]
            state.memory_diagnostic = exc.diagnostic() if hasattr(exc,'diagnostic') else dict(code='budget' if '预算' in str(exc) else 'memory_review',details=type(exc).__name__)
            state = self.repo.save(state, state.version)
            log.warning('memory project=%s operation=%s failed=%s', pid, state.operation_id, type(exc).__name__)
        return state

    def edit_memory(self, pid, expected, number, text, candidate=False):
        state = self._editable(pid, expected)
        data = Memory.model_validate_json(text)
        if number not in state.chapters or not state.chapters[number].final:
            raise ValueError('记忆必须关联已定稿章节')
        self._validate_memory(state, number, data)
        if data.conflicts:
            raise ValueError('请先处理 conflicts 中的冲突，再确认保存')
        if candidate:
            state.memory_candidates[number] = data
        else:
            if number not in state.memories:
                raise ValueError('该章没有正式记忆，请审阅候选后重试同步')
            state.memories[number].data = data
            if any(n > number for n in state.memories):
                state.pending_from = min(state.pending_from or number + 1, number + 1)
                state.memory_status = 'pending'
                state.memory_candidates = {n: m for n, m in state.memory_candidates.items() if n <= number}
        return self.repo.save(state, expected)

    def history(self, pid, query):
        return search(self.repo.load(pid), query)

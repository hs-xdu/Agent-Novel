import pytest
from models.creation import TaskSpec
from models.domain import Project,Document,Settings
from llm.client import DemoWriter
from agent.service import NovelService
from agent.creation_tasks import CreationTaskService
from agent.chapter_workflow import ChapterCreationWorkflow
from storage.repository import Repository

@pytest.fixture
def setup(tmp_path):
    repo=Repository(tmp_path/'projects');s=repo.create(Project(title='连续创作'))
    s.documents={'settings':Document(approved=Settings(worldbuilding='世界',rules=[],main_conflict='冲突',characters=[],factions=[]).model_dump_json()),'main':Document(approved='全书'), 'volume:1':Document(approved='分卷')}
    s=repo.save(s,s.version);service=NovelService(repo,DemoWriter());tasks=CreationTaskService(service)
    s=tasks.create(s.project.project_id,s.version,TaskSpec(volume=1,start=1))
    return service,tasks,s,next(iter(s.creation_tasks))

async def test_three_chapters_are_isolated_and_use_latest_work_memory(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id;seen=[]
    original=service.writer.text
    async def capture(kind,request):
        import json
        seen.append((kind,json.loads(request)))
        return await original(kind,request)
    service.writer.text=capture
    before=service.repo.export(pid)
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    t=s.creation_tasks[tid]
    assert t.status=='completed' and t.completed==[1,2,3] and len(t.calls)==12
    assert not s.chapters and not s.memories and service.repo.export(pid)==before
    bodies=[d for k,d in seen if k=='working_body']
    assert bodies[1]['memory'][0]['version_id']==t.active[1]
    assert bodies[2]['memory'][-1]['memory']['summary']==t.memories[2]['data']['summary']
    assert not any(k.startswith('outline:') for k in s.documents)
    calls=len(t.calls)
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert len(s.creation_tasks[tid].calls)==calls
    s=tasks.adopt(pid,s.version,tid,[1])
    assert list(s.chapters)==[1] and s.memories[1].revision==s.chapters[1].revision
    s=tasks.adopt(pid,s.version,tid,[2,3])
    assert len(s.chapters)==3 and len(s.memories)==3

async def test_pause_budget_resume_does_not_regenerate_checkpoint(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    tasks.coordinator.mutate(pid,lambda state:setattr(state.creation_tasks[tid].spec,'max_calls',1))
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='paused' and s.creation_tasks[tid].step=='body'
    outline=s.creation_tasks[tid].outlines[1]
    tasks.extend_budget(pid,tid,100,1000000)
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='completed' and s.creation_tasks[tid].outlines[1]==outline
    assert len(s.creation_tasks[tid].calls)==12

async def test_edit_invalidates_suffix_and_adoption_is_atomic(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    with pytest.raises(ValueError):tasks.adopt(pid,s.version,tid,[2])
    assert not service.repo.load(pid).chapters
    s=tasks.edit(pid,s.version,tid,1,'作者修改正文')
    assert not s.creation_tasks[tid].completed and not s.creation_tasks[tid].memories
    with pytest.raises(ValueError):tasks.adopt(pid,s.version,tid,[1])
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='completed'
    assert s.creation_tasks[tid].versions[s.creation_tasks[tid].active[1]].text=='作者修改正文'

async def test_pause_and_cancel_no_new_requests(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    async def text(kind,request):
        tasks.control(pid,tid,'pause')
        return '已返回大纲'
    service.writer.text=text
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='paused' and len(s.creation_tasks[tid].calls)==1
    tasks.control(pid,tid,'cancel')
    with pytest.raises(ValueError):await ChapterCreationWorkflow(service).run(pid,tid)
    assert service.repo.load(pid).creation_tasks[tid].status=='cancelled'

async def test_dependency_change_blocks_and_manual_guard(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    with pytest.raises(ValueError):service.save_chapter(pid,s.version,1,'',1,'不能覆盖')
    tasks.control(pid,tid,'pause');s=service.repo.load(pid)
    s=service.save_document(pid,s.version,'main','新正式',True)
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='paused' and '依据' in s.creation_tasks[tid].reason
    assert not s.creation_tasks[tid].calls
    tasks.rebind(pid,tid)
    assert (await ChapterCreationWorkflow(service).run(pid,tid)).creation_tasks[tid].status=='completed'


async def test_unknown_result_requires_explicit_retry_and_keeps_reservation(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    original=service.writer.text
    async def fail(*args):raise ValueError('模型结果未知')
    service.writer.text=fail
    with pytest.raises(ValueError):await ChapterCreationWorkflow(service).run(pid,tid)
    s=service.repo.load(pid);assert len(s.creation_tasks[tid].calls)==1
    service.writer.text=original
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='paused' and '未知' in s.creation_tasks[tid].reason
    s=await ChapterCreationWorkflow(service).run(pid,tid,retry_unknown=True)
    assert s.creation_tasks[tid].status=='completed' and len(s.creation_tasks[tid].calls)==13

async def test_model_change_and_spec_update_require_explicit_rebind(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    tasks.coordinator.mutate(pid,lambda state:setattr(state.creation_tasks[tid].spec,'max_calls',1))
    await ChapterCreationWorkflow(service).run(pid,tid)
    tasks.update_advice(pid,tid,'全局方向',{1:'第一章要求'})
    tasks.extend_budget(pid,tid,100,1000000)
    service.writer.model='different-model'
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='paused' and '模型' in s.creation_tasks[tid].reason
    tasks.rebind(pid,tid)
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='completed'
    assert s.creation_tasks[tid].versions[s.creation_tasks[tid].active[1]].suggestions['advice']=='全局方向'

async def test_physical_retries_are_counted_before_every_request(setup,monkeypatch):
    import httpx,json
    from test_llm import writer_for,response
    service,tasks,s,tid=setup;pid=s.project.project_id
    tasks.coordinator.mutate(pid,lambda state:setattr(state.creation_tasks[tid].spec,'max_calls',2))
    requests=[]
    def handler(request):
        requests.append(request)
        return httpx.Response(429,json={'error':{'message':'retry','type':'rate_limit'}})
    writer=writer_for(handler);service.writer=writer
    async def no_sleep(*args):pass
    monkeypatch.setattr('llm.client.asyncio.sleep',no_sleep)
    try:s=await ChapterCreationWorkflow(service).run(pid,tid)
    finally:await writer.client.close()
    assert len(requests)==2 and len(s.creation_tasks[tid].calls)==2
    assert s.creation_tasks[tid].status=='paused' and '预算' in s.creation_tasks[tid].reason

async def test_promotion_failure_does_not_publish_partial_batch(setup,monkeypatch):
    service,tasks,s,tid=setup;pid=s.project.project_id
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    def fail(*args):raise OSError('发布失败')
    monkeypatch.setattr('storage.repository.os.replace',fail)
    with pytest.raises(OSError):tasks.adopt(pid,s.version,tid,[1,2])
    actual=service.repo.load(pid)
    assert not actual.chapters and not actual.memories and not actual.creation_tasks[tid].adopted

async def test_restarted_worker_reuses_committed_outline(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    class Crash(BaseException):pass
    original=service.writer.text
    async def crash(kind,context):
        if kind=='working_body':raise Crash()
        return await original(kind,context)
    service.writer.text=crash
    with pytest.raises(Crash):await ChapterCreationWorkflow(service).run(pid,tid)
    current=service.repo.load(pid);outline=current.creation_tasks[tid].outlines[1]
    service.writer.text=original
    current=await ChapterCreationWorkflow(service).run(pid,tid,retry_unknown=True)
    assert current.creation_tasks[tid].outlines[1]==outline
    assert current.creation_tasks[tid].status=='completed'

async def test_working_memory_conflict_blocks_next_chapter(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    original=service.writer.structured
    async def conflict(kind,context,schema):
        result=await original(kind,context,schema)
        if kind=='working_memory':result.conflicts=['待作者核对事实']
        return result
    service.writer.structured=conflict
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='paused' and not s.creation_tasks[tid].completed
    tasks.review_memory(pid,tid,1,'作者核对接受此事实')
    service.writer.structured=original
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='completed'


async def test_explicit_draft_import_preserves_original_until_adopted(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    tasks.control(pid,tid,'cancel');s=service.repo.load(pid)
    s=service.save_chapter(pid,s.version,1,'原稿',1,'作者原始草稿')
    with pytest.raises(ValueError):tasks.create(pid,s.version,TaskSpec(volume=1,start=1,count=1))
    s=tasks.create(pid,s.version,TaskSpec(volume=1,start=1,count=1,import_drafts=True))
    tid=list(s.creation_tasks)[-1]
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.chapters[1].draft=='作者原始草稿' and not s.chapters[1].final
    assert s.creation_tasks[tid].versions[s.creation_tasks[tid].active[1]].text=='作者原始草稿'
    s=tasks.adopt(pid,s.version,tid,[1]);assert s.chapters[1].final=='作者原始草稿'


async def test_incomplete_candidate_requires_real_edit_before_continuing(setup):
    from llm.errors import IncompleteGeneration
    service,tasks,s,tid=setup;pid=s.project.project_id;original=service.writer.text
    async def incomplete(kind,request):
        if kind=='working_body':raise IncompleteGeneration('输出不完整',partial_text='未完成片段')
        return await original(kind,request)
    service.writer.text=incomplete
    with pytest.raises(IncompleteGeneration):await ChapterCreationWorkflow(service).run(pid,tid)
    s=service.repo.load(pid);id=s.creation_tasks[tid].partial_versions[0]
    assert not s.creation_tasks[tid].completed and not s.chapters
    s=tasks.edit(pid,s.version,tid,1,'未完成片段',id)
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='paused' and '补全' in s.creation_tasks[tid].reason
    s=tasks.edit(pid,s.version,tid,1,'补全后的完整正文')
    service.writer.text=original
    assert (await ChapterCreationWorkflow(service).run(pid,tid)).creation_tasks[tid].status=='completed'

async def test_one_revision_is_checked_and_author_notes_are_version_bound(setup):
    import json
    from models.review import ReviewIssue,Evidence
    service,tasks,s,tid=setup;pid=s.project.project_id;original=service.writer.structured;original_text=service.writer.text;reviews=[]
    async def structured(kind,request,schema):
        out=await original(kind,request,schema)
        if kind=='working_review':
            data=json.loads(request);reviews.append(data['body'])
            if len(reviews)==1:out.issues=[ReviewIssue(type='time',severity='warning',explanation='时间衔接',location=data['body'][:2],evidence=[Evidence(source='main',quote='全书')],suggestion='补充过渡',auto_fixable=True)]
        return out
    async def revise(kind,request):
        if kind=='working_revision':return json.loads(request)['body']+'\n补充过渡。'
        return await original_text(kind,request)
    service.writer.structured=structured;service.writer.text=revise
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    assert s.creation_tasks[tid].status=='completed' and len(reviews)==4
    assert '补充过渡' in reviews[1] and len(s.creation_tasks[tid].calls)==14

@pytest.mark.parametrize('mode',['responses','chat'])
async def test_sdk_usage_is_recorded_without_changing_return_contract(setup,mode):
    import httpx,json
    from test_llm import writer_for,response
    service,tasks,s,tid=setup;pid=s.project.project_id
    tasks.coordinator.mutate(pid,lambda state:setattr(state.creation_tasks[tid].spec,'max_calls',1))
    def handler(request):
        if mode=='responses':
            data=response('大纲');data['usage']={'input_tokens':10,'output_tokens':4,'total_tokens':14}
        else:data={'id':'x','object':'chat.completion','created':1,'model':'test','choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':'大纲'}}],'usage':{'prompt_tokens':10,'completion_tokens':4,'total_tokens':14}}
        return httpx.Response(200,json=data)
    writer=writer_for(handler);writer.api_mode=mode;service.writer=writer
    try:s=await ChapterCreationWorkflow(service).run(pid,tid)
    finally:await writer.client.close()
    assert s.creation_tasks[tid].calls[0].usage['total_tokens']==14
    assert s.creation_tasks[tid].outlines[1]=='大纲' and s.creation_tasks[tid].status=='paused'

async def test_formal_prefix_edit_after_partial_adoption_blocks_work(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    s=await ChapterCreationWorkflow(service).run(pid,tid);s=tasks.adopt(pid,s.version,tid,[1])
    # External/manual formal revision must not silently reuse the old working prefix.
    s.chapters[1].final='正式内容改变';s=service.repo.save(s,s.version)
    with pytest.raises(ValueError):tasks.adopt(pid,s.version,tid,[2])
    assert not service.repo.load(pid).chapters.get(2)


async def test_cancel_cooperatively_interrupts_inflight_request(setup):
    import asyncio
    service,tasks,s,tid=setup;pid=s.project.project_id;entered=asyncio.Event()
    async def slow(*args):entered.set();await asyncio.sleep(60);return '不应采用'
    service.writer.text=slow
    job=asyncio.create_task(ChapterCreationWorkflow(service).run(pid,tid))
    await entered.wait();tasks.control(pid,tid,'cancel')
    s=await asyncio.wait_for(job,2)
    assert s.creation_tasks[tid].status=='cancelled' and not s.creation_tasks[tid].completed
    assert s.creation_tasks[tid].calls[0].status=='unknown' and not s.chapters


async def test_editing_later_invalid_chapter_does_not_skip_earlier_rebuild(setup):
    service,tasks,s,tid=setup;pid=s.project.project_id
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    s=tasks.edit(pid,s.version,tid,1,'先修改第一章')
    s=tasks.edit(pid,s.version,tid,2,'再修改第二章')
    assert s.creation_tasks[tid].number==1
    s=await ChapterCreationWorkflow(service).run(pid,tid)
    t=s.creation_tasks[tid]
    assert t.status=='completed'
    assert t.versions[t.active[1]].text=='先修改第一章'
    assert t.versions[t.active[2]].text=='再修改第二章'

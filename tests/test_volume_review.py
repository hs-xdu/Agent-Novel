import json
import pytest
from models.domain import Project,Document,State
from models.review import ReviewOutput,ReviewIssue,Evidence
from agent.service import NovelService
from llm.client import DemoWriter
from storage.repository import Repository,ConflictError
from agent.review_policy import report_state
from agent.status_reader import StatusReader
from models.guidance import Selection

DIMENSIONS={d:'checked' for d in ('planning','time','event','character','world','causality','handoff','coverage')}

class Writer(DemoWriter):
    def __init__(self,issues=0):self.remaining=issues;self.checks=0;self.revisions=0;self.inputs=[]
    async def structured(self,task,context,schema):
        if schema is not ReviewOutput:return await super().structured(task,context,schema)
        self.checks+=1;data=json.loads(context);self.inputs.append(data)
        issue=[]
        if self.remaining:
            self.remaining-=1
            issue=[ReviewIssue(type='time',severity='error',explanation='时间倒退',location=data['candidate'],evidence=[Evidence(source='main',quote='主线')],suggestion='向前推进',auto_fixable=True)]
        return ReviewOutput(dimensions=DIMENSIONS,issues=issue,insufficient=[],summary='检查记录')
    async def text(self,task,context):
        if task=='volume_revision':
            self.revisions+=1;data=json.loads(context);self.inputs.append(data)
            return data['candidate']+'修订'
        return await super().text(task,context)

@pytest.fixture
def setup(tmp_path):
    service=NovelService(Repository(tmp_path/'projects'),Writer())
    s=service.repo.create(Project(title='验收'))
    s.documents={'settings':Document(approved=json.dumps(dict(worldbuilding='世界',rules=[],main_conflict='冲突',characters=[],factions=[]))), 'main':Document(approved='主线')}
    s.book_plan.approved='分卷职责'
    return service,service.repo.save(s,s.version)

@pytest.mark.parametrize('rounds,expected',[(0,0),(1,1),(2,2),(3,2)])
async def test_bounded_revision_preserves_formal_and_all_candidates(setup,rounds,expected):
    service,s=setup;service.writer=Writer(rounds)
    s.documents['volume:1']=Document(approved='旧正式',draft='候选')
    s=service.repo.save(s,s.version)
    s=await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    run=list(s.volume_review_runs.values())[-1]
    assert run.rounds==expected and run.calls==1+expected*2
    assert len(s.volume_candidates)==expected+1
    assert s.documents['volume:1'].approved=='旧正式'
    assert len(s.volume_reports)==expected+1
    assert report_state(s,'volume:1')==('存在待处理问题' if rounds==3 else '未发现明显问题')

async def test_reference_expiry_and_metadata_is_not_a_dependency(setup):
    service,s=setup;s=await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    assert report_state(s,'volume:1')=='未发现明显问题'
    s=service.repo.save(s,s.version)
    assert report_state(s,'volume:1')=='未发现明显问题'
    s.documents['volume:2']=Document(approved='新增分卷')
    assert report_state(s,'volume:1')=='检查结果已过期'
    assert report_state(s,'volume:1','本地编辑')=='检查结果已过期'

async def test_failure_keeps_candidate_and_marks_failed(setup):
    service,s=setup
    async def fail(*args):raise ValueError('模拟输出格式错误')
    service.writer.structured=fail
    with pytest.raises(ValueError):await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    s=service.repo.load(s.project.project_id)
    assert s.documents['volume:1'].draft=='候选' and len(s.volume_candidates)==1
    assert list(s.volume_review_runs.values())[-1].status=='failed'
    assert StatusReader.read(s,Selection('document','volume:1')).review=='检查失败'

async def test_coverage_demo_and_manual_adoption(setup):
    service,s=setup;service.writer=DemoWriter()
    s=await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    assert report_state(s,'volume:1')=='资料不足'
    with pytest.raises(ValueError):service.approve_volume(s.project.project_id,s.version,'volume:1','候选')
    s=service.approve_volume(s.project.project_id,s.version,'volume:1','候选','作者自行核对')
    assert s.documents['volume:1'].approved=='候选'
    assert '作者自行核对'==s.volume_adoptions['volume:1']['reason']

async def test_dispositions_are_version_bound(setup):
    service,s=setup;service.writer=Writer(1)
    s=await service.review_volume(s.project.project_id,s.version,'volume:1','候选',0)
    r=s.volume_reports[s.current_volume_reports['volume:1']]
    with pytest.raises(ValueError):service.dispose_volume_issue(s.project.project_id,s.version,r.id,r.issue_ids[0],'ignored',' ')
    s=service.dispose_volume_issue(s.project.project_id,s.version,r.id,r.issue_ids[0],'intentional','有意倒叙')
    assert report_state(s,'volume:1')=='问题已人工处理，待确认'
    s=service.save_document(s.project.project_id,s.version,'volume:1','修改候选')
    assert report_state(s,'volume:1')=='检查结果已过期'
    with pytest.raises(ValueError):service.dispose_volume_issue(s.project.project_id,s.version,r.id,r.issue_ids[0],'ignored','理由')

async def test_stop_and_repeat_terminate(setup):
    service,s=setup
    s=await service.review_volume(s.project.project_id,s.version,'volume:1','候选',stop=lambda:True)
    assert list(s.volume_review_runs.values())[-1].status=='stopped'
    assert service.writer.checks==0
    service.writer=Writer(5)
    async def repeat(*args):return '候选'
    service.writer.text=repeat
    s=await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    assert '重复' in list(s.volume_review_runs.values())[-1].stop_reason

async def test_invalid_evidence_is_not_a_valid_report(setup):
    service,s=setup
    async def bad(*args):return ReviewOutput(dimensions=DIMENSIONS,issues=[ReviewIssue(type='time',severity='error',explanation='错误',location='不在候选里',evidence=[Evidence(source='main',quote='主线')],suggestion='修复')],insufficient=[],summary='报告')
    service.writer.structured=bad
    with pytest.raises(ValueError):await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    assert not service.repo.load(s.project.project_id).volume_reports

async def test_generation_advice_survives_revision(setup):
    service,s=setup;service.writer=Writer(1)
    s=await service.generate_document(s.project.project_id,s.version,'volume:1','突出人物关系',800,'标准')
    s=await service.review_volume(s.project.project_id,s.version,'volume:1',s.documents['volume:1'].draft)
    assert all(c.advice=='突出人物关系' for c in s.volume_candidates.values())
    assert service.writer.inputs[1]['advice']=='突出人物关系'

def test_v1_read_is_non_destructive_and_save_upgrades(setup):
    service,s=setup;path=service.repo.project_path(s.project.project_id)/'revisions'/s.version/'state.json'
    data=json.loads(path.read_text(encoding='utf-8'));data['schema_version']=1
    for k in ('volume_candidates','volume_reports','volume_review_runs','current_volume_candidates','current_volume_reports','issue_dispositions','volume_adoptions','creation_tasks'):data.pop(k)
    path.write_text(json.dumps(data),encoding='utf-8');before=path.read_bytes()
    loaded=service.repo.load(s.project.project_id)
    assert loaded.schema_version==3 and path.read_bytes()==before
    saved=service.repo.save(loaded,loaded.version)
    assert saved.schema_version==3 and path.read_bytes()==before


async def test_budget_rejection_never_calls_model(setup,monkeypatch):
    service,s=setup;monkeypatch.setenv('NOVEL_CONTEXT_TOKENS','100')
    with pytest.raises(Exception,match='预算'):await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    s=service.repo.load(s.project.project_id)
    assert service.writer.checks==0 and s.documents['volume:1'].draft=='候选'
    assert list(s.volume_review_runs.values())[-1].diagnostic['code']=='budget'

async def test_external_changes_are_not_overwritten(setup):
    service,s=setup
    async def external(*args):
        latest=service.repo.load(s.project.project_id);latest.project.genre='外部修改'
        service.repo.save(latest,latest.version)
        return ReviewOutput(dimensions=DIMENSIONS,issues=[],insufficient=[],summary='报告')
    service.writer.structured=external
    with pytest.raises(ConflictError):await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    current=service.repo.load(s.project.project_id)
    assert current.project.genre=='外部修改' and not current.volume_reports
    assert StatusReader.read(current,Selection('document','volume:1')).review=='上次验收已中断'

async def test_gate_rejects_other_service_instances(setup):
    from filelock import FileLock
    service,s=setup;gate=FileLock(str(service.repo.project_path(s.project.project_id)/'.volume-review.lock'))
    with gate:
        other=NovelService(service.repo,Writer())
        with pytest.raises(ValueError,match='已有'):await other.review_volume(s.project.project_id,s.version,'volume:1','候选')

async def test_revision_failure_and_step_boundary_stop(setup):
    service,s=setup;service.writer=Writer(1)
    async def fail(*args):raise ValueError('修订失败')
    service.writer.text=fail
    with pytest.raises(ValueError,match='修订失败'):await service.review_volume(s.project.project_id,s.version,'volume:1','候选')
    s=service.repo.load(s.project.project_id)
    assert len(s.volume_reports)==1 and s.documents['volume:1'].draft=='候选'
    service.writer=Writer(1)
    s=await service.review_volume(s.project.project_id,s.version,'volume:1','候选',stop=lambda:service.writer.checks>0)
    assert list(s.volume_review_runs.values())[-1].status=='stopped'
    assert service.writer.revisions==0


@pytest.mark.parametrize('mode',['responses','chat'])
async def test_review_sdk_contract_for_both_protocols(mode):
    import httpx
    from test_llm import writer_for,response
    requests=[]
    payload=ReviewOutput(dimensions=DIMENSIONS,issues=[],insufficient=[],summary='模拟报告').model_dump_json()
    def handler(request):
        data=json.loads(request.content);requests.append(data)
        if mode=='responses':return httpx.Response(200,json=response(payload))
        return httpx.Response(200,json={'id':'test','object':'chat.completion','created':1,'model':'test','choices':[{'index':0,'finish_reason':'stop','message':{'role':'assistant','content':payload}}]})
    writer=writer_for(handler);writer.api_mode=mode
    try:
        result=await writer.structured('volume_review','{}',ReviewOutput)
        assert result.summary=='模拟报告'
        if mode=='chat':assert requests[0]['max_tokens']==6000
        else:
            schema=requests[0]['text']['format']['schema']
            assert schema['$defs']['ReviewDimensions']['additionalProperties'] is False
            assert len(schema['$defs']['ReviewDimensions']['required'])==8
    finally:await writer.client.close()

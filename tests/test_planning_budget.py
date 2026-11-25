import json
import pytest
from agent.service import NovelService
from llm.client import DemoWriter
from llm.errors import ModelError
from memory.planning import build_planning_context,volume_digest
from memory.budget import request_cost,input_budget
from memory.context import encode
from models.domain import State,Project,Document,MemoryRecord,Memory
from storage.repository import Repository
from test_llm import writer_for


def state():
    return State(project=Project(title='测试'),documents={
        'main':Document(approved='全书主线'),
        'settings':Document(approved=json.dumps(dict(worldbuilding='荒年',rules=['不能凭空生粮'],main_conflict='求生',characters=[dict(character_id='a',name='甲',personality='谨慎',abilities='种田',relationships=[])],factions=[]),ensure_ascii=False)),
        'volume:1':Document(approved='# 第一卷\n## 核心目标\n春播\n## 主要事件\n查册\n## 人物发展\n官吏同意合作\n## 主要冲突\n重复概括\n## 阶段结局\n下种')})


def record(n,summary,person_state):
    return MemoryRecord(chapter=n,revision=1,data=Memory(summary=summary,world_facts=[],events=[],timeline=[],foreshadowing=[],conflicts=[],characters=[dict(character_id='a',name='甲',state=person_state,relationships=[])]))


def test_planning_preserves_core_and_discloses_condensation():
    s=state();s.memories={1:record(1,'前章','旧状态'),2:record(2,'后章','新状态')}
    d=build_planning_context(s)
    assert d['settings']['rules']==['不能凭空生粮']
    assert d['character_states'][0]['state']=='新状态' and len(d['character_states'])==1
    assert d['settings']['characters'][0]['relationships']==[]
    assert '官吏同意合作' in d['parents']['volume:1'] and '下种' in d['parents']['volume:1']
    assert d['coverage']['volume_sections_omitted']=={'volume:1':['主要冲突']}
    assert '完整性格能力未附' in d['coverage']['character_scope']
    assert s.memories[1].data.characters[0].state=='旧状态'
    assert volume_digest('没有标准标题的完整大纲')[0]=='没有标准标题的完整大纲'
    assert 'clue-01' in volume_digest('## 冲突与伏笔\nclue-01 界碑')[0]


def test_optional_history_drops_whole_records_with_visible_coverage(monkeypatch):
    s=state();s.memories={1:record(1,'完整摘要标记。'*1000,'当前状态')}
    base=build_planning_context(s,validate=False)
    base['history']=[];base['coverage']['history_included']=[]
    monkeypatch.setenv('NOVEL_CONTEXT_TOKENS',str(6000+request_cost('roadmap',encode(base))+20))
    d=build_planning_context(s)
    assert d['history']==[] and d['coverage']['history_total']==1
    assert d['coverage']['history_included']==[]
    assert request_cost('roadmap',encode(d))<=input_budget()


async def test_excess_mandatory_input_fails_before_sdk_and_has_safe_numbers(monkeypatch):
    monkeypatch.setenv('NOVEL_CONTEXT_TOKENS','6100')
    calls=[]
    writer=writer_for(lambda request:calls.append(request))
    try:
        with pytest.raises(ModelError) as caught:
            await writer.text('roadmap',encode(dict(candidate='PRIVATE_NOVEL_TEXT'*1000)))
        error=caught.value
        assert error.code=='budget' and not calls
        for text in ('可用输入预算：100','本地估算输入','预留输出：6000','超出预算','待审阅候选','未发送模型请求'):
            assert text in error.details
        assert 'PRIVATE_NOVEL_TEXT' not in error.details
    finally: await writer.client.close()


async def test_volume_and_audit_count_extras_without_duplicate_sources(tmp_path):
    repo=Repository(tmp_path/'projects');s=repo.create(Project(title='测试'))
    s.documents=state().documents;s=repo.save(s,s.version)
    service=NovelService(repo,DemoWriter());calls=[]
    async def capture(task,context):
        calls.append((task,json.loads(context)))
        assert request_cost(task,context)<=input_budget()
        return '候选结果'
    service.writer.text=capture
    s=await service.generate_document(s.project.project_id,s.version,'volume:2')
    assert 'continuity' not in calls[-1][1] and 'existing' not in calls[-1][1]
    assert 'settings' not in calls[-1][1]['parents']
    s=await service.audit_volume(s.project.project_id,s.version,'volume:1',s.documents['volume:1'].approved)
    assert 'volume:1' not in calls[-1][1]['parents']
    assert calls[-1][1]['candidate'].endswith('下种')


async def test_necessary_budget_failure_does_not_save_candidate(tmp_path,monkeypatch):
    repo=Repository(tmp_path/'projects');s=repo.create(Project(title='测试'));s.documents=state().documents;s=repo.save(s,s.version)
    service=NovelService(repo,DemoWriter())
    monkeypatch.setenv('NOVEL_CONTEXT_TOKENS','6100')
    with pytest.raises(ModelError):await service.generate_book_plan(s.project.project_id,s.version)
    assert repo.load(s.project.project_id).version==s.version
    assert not repo.load(s.project.project_id).book_plan.draft

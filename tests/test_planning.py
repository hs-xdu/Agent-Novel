import json
import pytest
from agent.service import NovelService
from llm.client import DemoWriter
from models.domain import State,Project,Document
from storage.repository import Repository


@pytest.fixture
def setup(tmp_path):
    service=NovelService(Repository(tmp_path/'projects'),DemoWriter())
    state=service.repo.create(Project(title='规划测试'))
    state.documents={'settings':Document(approved=__import__('json').dumps(dict(worldbuilding='测试世界',rules=[],main_conflict='求生',characters=[],factions=[]),ensure_ascii=False)),'main':Document(approved='全书主线'),'volume:1':Document(approved='春播，周衡已同意合作')}
    return service,service.repo.save(state,state.version)


async def test_roadmap_candidate_confirmation_and_reload(setup):
    service,s=setup;pid=s.project.project_id
    s=await service.generate_book_plan(pid,s.version)
    assert s.book_plan.draft and not s.book_plan.approved
    s=service.save_book_plan(pid,s.version,s.book_plan.draft,True)
    assert service.repo.load(pid).book_plan.approved and s.planning_review_from==1
    assert s.documents['volume:1'].approved=='春播，周衡已同意合作'
    assert not s.chapters
    s=service.acknowledge_planning_review(pid,s.version)
    assert s.planning_review_from is None


async def test_new_volume_receives_other_volumes_and_confirmed_roadmap(setup):
    service,s=setup;pid=s.project.project_id
    s=service.save_book_plan(pid,s.version,'第二卷秋收，第三卷过冬',True)
    seen=[]
    async def capture(task,context):seen.append((task,json.loads(context)));return '第二卷候选'
    service.writer.text=capture
    s=await service.generate_document(pid,s.version,'volume:2')
    data=seen[0][1]['continuity']
    assert data['roadmap']=='第二卷秋收，第三卷过冬'
    assert '周衡已同意合作' in data['parents']['volume:1']
    assert not s.documents['volume:2'].approved


async def test_audit_preserves_formal_versions_and_invalidates_on_edit(setup):
    service,s=setup;pid=s.project.project_id
    s=await service.audit_volume(pid,s.version,'volume:1','新候选')
    assert s.planning_reviews['volume:1'] and s.documents['volume:1'].draft=='新候选'
    assert s.documents['volume:1'].approved=='春播，周衡已同意合作'
    s=service.save_document(pid,s.version,'volume:1','修改后的候选')
    assert not s.planning_reviews
    s=service.save_document(pid,s.version,'volume:1','修改后的候选',True)
    assert s.planning_review_from==1


def test_old_state_loads_without_planning_fields():
    state=State.model_validate({'project':{'title':'旧项目'}})
    assert not state.book_plan.approved and not state.planning_reviews

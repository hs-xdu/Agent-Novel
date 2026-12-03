import pytest
from models.domain import State, Project, Document, Chapter
from models.guidance import Selection, RuntimeContext, EditorContext
from agent.status_reader import StatusReader
from agent.next_action import NextActionResolver


def resolve(state, selection=Selection(), runtime=RuntimeContext(), editor=EditorContext()):
    before = state.model_dump_json() if state else None
    result = NextActionResolver.resolve(StatusReader.read(state, selection, runtime, editor))
    assert state is None or state.model_dump_json() == before
    return result


def ready():
    s = State(project=Project(title='测试'), version='v1')
    s.documents = {k:Document(approved='正式资料') for k in ('settings','main','volume:1','outline:1')}
    s.chapters[1] = Chapter(number=1)
    return s


def test_empty_and_legacy_project():
    assert resolve(None).primary.id == 'create_project'
    s = State.model_validate({'project':{'title':'旧项目'},'version':'old'})
    assert resolve(s).snapshot.selection.key == 'settings'
    s = ready()
    assert not s.book_plan.approved
    assert resolve(s).snapshot.selection.kind == 'chapter'


def test_chapter_workflow_and_incomplete_formal_protection():
    s = ready(); selection = Selection('chapter')
    assert resolve(s,selection).primary.id == 'generate_body'
    s.chapters[1].draft = '正文'
    assert resolve(s,selection).primary.id == 'finalize'
    s.chapters[1].draft_incomplete = True
    r = resolve(s,selection)
    assert r.primary.id == 'edit_body'
    assert not next(a for a in r.actions if a.id == 'finalize').enabled
    s.chapters[1].final = '旧正文'
    r = resolve(s,selection)
    assert r.snapshot.content == '正式' and r.snapshot.modified
    assert r.snapshot.memory == '需要重建'


@pytest.mark.parametrize('status,label', [('pending','未同步'),('failed','同步失败'),('updating','未同步（上次操作已中断）')])
def test_memory_failure_is_not_completion(status,label):
    s=ready(); s.memory_status=status
    r=resolve(s,Selection('chapter'))
    assert r.snapshot.memory == label
    assert r.primary.id == 'retry_memory'
    assert not next(a for a in r.actions if a.id == 'generate_body').enabled
    assert resolve(s,Selection('chapter'),RuntimeContext('running',operation='memory')).snapshot.memory == '同步中'
    # Planning remains available while memory is pending.
    assert next(a for a in resolve(s,Selection('document','volume:1')).actions if a.id == 'generate_document').enabled


def test_review_never_infers_pass_and_editor_invalidates_report():
    s=ready(); s.documents['volume:1'].draft='候选'; s.planning_reviews['volume:1']='检查通过，没有问题'
    sel=Selection('document','volume:1')
    r=resolve(s,sel)
    assert '待人工判断' in r.snapshot.review
    assert r.primary.id == 'approve_document'
    assert resolve(s,sel,editor=EditorContext('修改')).snapshot.review == '需重新检查'
    assert resolve(s,sel,RuntimeContext('failed','volume:1','audit')).snapshot.review == '检查失败'
    assert resolve(s,sel,RuntimeContext('running','volume:1','audit')).snapshot.review == '检查中'


def test_previous_chapter_and_selected_volume_constraints():
    s=ready(); s.chapters[2]=Chapter(number=2,volume=2)
    s.documents['outline:2']=Document(approved='第二章大纲')
    r=resolve(s,Selection('chapter',number=2,volume=1))
    a=next(a for a in r.actions if a.id == 'generate_body')
    assert not a.enabled and 'volume:2' in a.reason and '定稿前章' in a.reason
    assert '第2卷' in r.snapshot.label


def test_busy_and_failure_are_transient_and_do_not_mutate_state():
    s=ready()
    r=resolve(s,Selection('chapter'),RuntimeContext('running'))
    assert r.primary.id == 'wait' and not r.primary.enabled
    assert resolve(s,Selection('chapter'),RuntimeContext('failed')).snapshot.content == '未创建'
    assert resolve(s,Selection('chapter')).snapshot.task == 'idle'


def test_formal_only_old_document_is_not_a_modified_candidate():
    s=ready()
    r=resolve(s,Selection('document','main'))
    assert r.snapshot.content == '正式' and not r.snapshot.modified
    assert not next(a for a in r.actions if a.id == 'retry_memory').enabled
    # An explicitly cleared editor is a modification and must not overwrite formal data.
    r=resolve(s,Selection('document','main'),editor=EditorContext(''))
    assert r.snapshot.modified
    assert s.documents['main'].approved == '正式资料'

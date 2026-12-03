from test_desktop import window,create
from models.domain import Document,Settings
from app.creation_task_panel import CreationTaskPanel

def prepare(window):
    create(window);s=window.state
    s.documents={'settings':Document(approved=Settings(worldbuilding='世界',rules=[],main_conflict='冲突',characters=[],factions=[]).model_dump_json()),'main':Document(approved='主线'),'volume:1':Document(approved='分卷')}
    window.state=window.repo.save(s,s.version);window.refresh()

def test_modeless_continuous_task_and_prefix_adoption(window,qtbot,monkeypatch):
    prepare(window);window.open_creation_tasks();panel=window.creation_panel
    assert isinstance(panel,CreationTaskPanel)
    panel.count.setValue(3);panel.advice.setPlainText('保持慢节奏');panel.per_chapter.setPlainText('2:重点写对话')
    panel.create();assert window.job is not None
    assert panel.isEnabled()
    qtbot.waitUntil(lambda:window.job is None,timeout=60000)
    s,t=panel.current()
    assert t.status=='completed' and t.completed==[1,2,3]
    assert not s.chapters and '工作版本' in window.continue_button.text()
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox,'question',lambda *args:QMessageBox.StandardButton.Yes)
    panel.chapter.setCurrentIndex(0);panel.adopt()
    assert list(window.state.chapters)==[1]

def test_task_budget_pause_and_controls_remain_enabled(window,qtbot):
    prepare(window);window.open_creation_tasks();panel=window.creation_panel
    panel.calls.setValue(1);panel.create()
    qtbot.waitUntil(lambda:window.job is None,timeout=30000)
    _,t=panel.current();assert t.status=='paused'
    assert '预算' in panel.status.text()
    panel.calls.setValue(100);panel.budget();panel.resume()
    qtbot.waitUntil(lambda:window.job is None,timeout=60000)
    assert panel.current()[1].status=='completed'


def test_unsaved_working_edit_is_not_silently_adopted(window,qtbot):
    prepare(window);window.open_creation_tasks();panel=window.creation_panel
    panel.count.setValue(1);panel.create()
    qtbot.waitUntil(lambda:window.job is None,timeout=30000)
    panel.body.insertPlainText('尚未保存的人工修改')
    panel.adopt()
    assert not window.repo.load(panel.pid).chapters
    assert '先保存' in panel.status.text()
    panel.edit()
    assert not panel.body.document().isModified()
    assert panel.current()[1].status=='paused'

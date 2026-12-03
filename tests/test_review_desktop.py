from test_desktop import window,create
from models.domain import Document,Settings
from app.volume_review_panel import VolumeReviewPanel


def prepare(window):
    create(window);s=window.state
    s.documents['settings']=Document(approved=Settings(worldbuilding='世界',rules=[],main_conflict='冲突',characters=[],factions=[]).model_dump_json())
    s.documents['main']=Document(approved='正式主线');s.book_plan.approved='分卷职责'
    window.state=window.repo.save(s,s.version);window.refresh()
    window.navigation.setCurrentRow(1);window.kind.setCurrentIndex(window.kind.findData('volume'))


def test_generation_auto_review_and_adoption(window,qtbot):
    prepare(window);window.idea.setText('增加人物冲突')
    window.generate_document()
    qtbot.waitUntil(lambda:window.job is None,timeout=30000)
    assert len(window.state.volume_reports)==1 and len(window.state.volume_candidates)==1
    assert '资料不足' in window.guidance_panel.state_label.text()
    panel=VolumeReviewPanel(window,'volume:1');qtbot.addWidget(panel)
    assert panel.candidates.count()==1 and '离线演示' in panel.details.toPlainText()
    window.confirm=lambda *args:True;window.save_document(True)
    assert window.state.documents['volume:1'].approved
    assert window.state.volume_adoptions['volume:1']['reason']


def test_generate_only_and_budget_preview(window,qtbot):
    prepare(window);window.auto_review.setCurrentIndex(2)
    assert 'schema' in window.audit_budget.text()
    window.generate_document();qtbot.waitUntil(lambda:window.job is None,timeout=30000)
    assert window.state.volume_candidates and not window.state.volume_reports
    assert not window.stop_review_button.isVisible()

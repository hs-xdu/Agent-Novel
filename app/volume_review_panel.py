"""Human review dialog. Models own findings; authors own dispositions."""
from PySide6.QtWidgets import QDialog,QVBoxLayout,QHBoxLayout,QComboBox,QListWidget,QPlainTextEdit,QPushButton,QInputDialog,QLabel
from agent.review_policy import report_state
from datetime import datetime,timezone,timedelta

DIMENSIONS={'planning':'全书规划','time':'时间连续性','event':'事件推进','character':'人物能力与关系','world':'世界规则','causality':'因果与资源','handoff':'前后卷交接','coverage':'资料完整性'}

def display_time(value):
    return datetime.fromisoformat(value).astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')


class VolumeReviewPanel(QDialog):
    def __init__(self,owner,key):
        super().__init__(owner);self.owner=owner;self.key=key
        self.setWindowTitle('分卷问题与候选历史');self.resize(950,650)
        layout=QVBoxLayout(self)
        self.status=QLabel();self.status.setWordWrap(True);layout.addWidget(self.status)
        self.reports=QComboBox();layout.addWidget(self.reports)
        self.issues=QListWidget();self.issues.setMaximumHeight(150);layout.addWidget(self.issues)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);layout.addWidget(self.details)
        row=QHBoxLayout();layout.addLayout(row)
        for label,decision in [('说明有意安排','intentional'),('说明理由后忽略','ignored')]:
            button=QPushButton(label);row.addWidget(button);button.clicked.connect(lambda checked=False,d=decision:self.dispose(d))
        self.candidates=QComboBox();layout.addWidget(self.candidates)
        compare=QHBoxLayout();layout.addLayout(compare)
        self.before=QPlainTextEdit();self.after=QPlainTextEdit()
        for editor in (self.before,self.after):editor.setReadOnly(True);compare.addWidget(editor)
        self.reports.currentIndexChanged.connect(self.load_report);self.issues.currentRowChanged.connect(self.load_issue)
        self.candidates.currentIndexChanged.connect(self.load_candidate)
        self.reload()

    def reload(self):
        s=self.owner.state
        runs=[r for r in s.volume_review_runs.values() if r.key==self.key]
        run=runs[-1] if runs else None
        outcome=(('；上次任务：'+('中断（可重新检查）' if run.status=='running' else {'completed':'已结束','failed':'失败','stopped':'已停止','interrupted':'已中断'}.get(run.status,run.status))+'；'+run.stop_reason+'；'+run.error) if run else '')
        self.status.setText('当前检查：'+report_state(s,self.key)+outcome+'；左侧为父候选，右侧为所选候选。')
        self.reports.blockSignals(True);self.reports.clear()
        for r in s.volume_reports.values():
            if r.key==self.key:self.reports.addItem(display_time(r.created_at)+' · '+r.output.summary,r.id)
        self.reports.setCurrentIndex(self.reports.count()-1);self.reports.blockSignals(False);self.load_report()
        self.candidates.blockSignals(True);self.candidates.clear()
        for c in s.volume_candidates.values():
            if c.key==self.key:self.candidates.addItem(display_time(c.created_at)+' · '+{'manual':'手工候选','generated':'生成候选','revision':'修订候选','legacy':'历史候选'}[c.source],c.id)
        self.candidates.setCurrentIndex(self.candidates.count()-1);self.candidates.blockSignals(False);self.load_candidate()

    def load_report(self,*args):
        self.issues.clear();r=self.owner.state.volume_reports.get(self.reports.currentData())
        if not r:self.details.setPlainText('暂无结构化报告。旧报告仍保留在原页面。');return
        handled={d.issue_id for d in self.owner.state.issue_dispositions if d.report_id==r.id}
        for id,issue in zip(r.issue_ids,r.output.issues):self.issues.addItem(('已人工处理 · ' if id in handled else '')+{'info':'提示','warning':'警告','error':'问题'}[issue.severity]+' · '+issue.explanation)
        if r.output.issues:self.issues.setCurrentRow(0)
        else:self.details.setPlainText(r.output.summary+'\n维度：'+'；'.join(DIMENSIONS[k]+'：'+('已检查' if v=='checked' else '资料不足') for k,v in r.output.dimensions.model_dump().items())+'\n资料不足：'+'；'.join(r.coverage.get('missing',[])+r.output.insufficient))

    def load_issue(self,index):
        r=self.owner.state.volume_reports.get(self.reports.currentData())
        if not r or not 0<=index<len(r.output.issues):return
        issue=r.output.issues[index];notes=[d.reason for d in self.owner.state.issue_dispositions if d.report_id==r.id and d.issue_id==r.issue_ids[index]]
        self.details.setPlainText('候选原文：'+issue.location+'\n'+issue.explanation+'\n依据：\n'+'\n'.join(e.source+'：'+e.quote for e in issue.evidence)+'\n建议：'+issue.suggestion+'\n作者说明：'+'；'.join(notes))

    def load_candidate(self,*args):
        s=self.owner.state;c=s.volume_candidates.get(self.candidates.currentData())
        if not c:return
        parent=s.volume_candidates.get(c.parent_id)
        self.before.setPlainText(parent.text if parent else '无父候选')
        self.after.setPlainText(c.text+'\n\n原始创作建议：'+c.advice)

    def dispose(self,decision):
        r=self.owner.state.volume_reports.get(self.reports.currentData());index=self.issues.currentRow()
        if not r or not 0<=index<len(r.issue_ids):return
        reason,ok=QInputDialog.getText(self,'作者说明','请填写处理理由（仅适用于本报告）：')
        if not ok:return
        result=self.owner.sync(lambda service:service.dispose_volume_issue(self.owner.state.project.project_id,self.owner.state.version,r.id,r.issue_ids[index],decision,reason))
        if result:self.owner.state=result;self.owner.refresh();self.reload()

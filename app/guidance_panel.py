from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QLabel, QPushButton, QMenu

class GuidancePanel(QFrame):
    requested = Signal(str)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self); layout.setContentsMargins(8, 4, 8, 4)
        self.state_label = QLabel(); self.state_label.setWordWrap(True); layout.addWidget(self.state_label)
        row = QHBoxLayout(); layout.addLayout(row)
        self.reason = QLabel(); self.reason.setWordWrap(True); row.addWidget(self.reason, 1)
        self.primary = QPushButton(); row.addWidget(self.primary)
        self.other = QPushButton('其他操作'); row.addWidget(self.other)
        self.menu = QMenu(self); self.other.setMenu(self.menu)
        self.primary.clicked.connect(lambda: self.requested.emit(self.action_id))
        self.action_id = ''

    def display(self, result):
        s = result.snapshot
        extra = (' · 有未采用修改' if s.modified else '') + (' · 内容未完成' if s.incomplete else '')
        phase = ('正文审阅' if s.facts.get('text') else '章节规划') if s.selection.kind == 'chapter' else '故事规划'
        self.state_label.setText(f'{s.label} · 阶段：{phase} · {s.content}{extra} · 检查：{s.review} · 记忆：{s.memory} · 任务：' + {'idle':'空闲','running':'运行中','completed':'本次操作已完成','failed':'本次操作失败','stopped':'已停止','paused':'已暂停','pausing':'正在暂停','queued':'待执行','cancelled':'已终止'}.get(s.task,s.task))
        self.reason.setText(result.reason + (' ' + '；'.join(s.warnings) if s.warnings else ''))
        self.action_id = result.primary.id
        self.primary.setText(result.primary.label); self.primary.setEnabled(result.primary.enabled)
        self.primary.setToolTip(result.primary.reason)
        self.menu.clear()
        for decision in result.actions:
            action = self.menu.addAction(decision.label + ('：' + decision.reason if not decision.enabled else ''))
            action.setEnabled(decision.enabled)
            action.triggered.connect(lambda checked=False, id=decision.id: self.requested.emit(id))

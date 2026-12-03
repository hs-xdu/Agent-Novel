"""Modeless controls remain usable while the ordinary editor is disabled."""
from PySide6.QtWidgets import QDialog,QScrollArea,QWidget,QCheckBox,QVBoxLayout,QHBoxLayout,QLabel,QPlainTextEdit,QComboBox,QSpinBox,QPushButton,QFormLayout,QInputDialog,QMessageBox
from agent.creation_tasks import CreationTaskService
from agent.chapter_workflow import ChapterCreationWorkflow
from models.creation import TaskSpec
from agent.service import NovelService
from llm.client import DemoWriter

LABELS={'queued':'待执行','running':'运行中','pausing':'正在暂停','paused':'已暂停','completed':'工作完成，待采用','failed':'失败','cancelled':'已终止'}

class CreationTaskPanel(QDialog):
    def __init__(self,owner):
        super().__init__(owner);self.owner=owner;self.pid=owner.state.project.project_id
        self.tasks=CreationTaskService(NovelService(owner.repo,DemoWriter()))
        self.setWindowTitle('连续创作与工作版本');self.resize(850,740)
        root=QVBoxLayout(self)
        self.status=QLabel();self.status.setWordWrap(True);root.addWidget(self.status)
        scroll=QScrollArea();scroll.setWidgetResizable(True);content=QWidget();scroll.setWidget(content)
        layout=QVBoxLayout(content);form=QFormLayout();layout.addLayout(form)
        self.volume=QSpinBox();self.volume.setRange(1,10000);self.volume.setValue(owner.volume.value())
        self.start=QSpinBox();self.start.setRange(1,100000)
        n=1
        while n in owner.state.chapters and owner.state.chapters[n].final:n+=1
        self.start.setValue(n)
        self.count=QSpinBox();self.count.setRange(1,30);self.count.setValue(3)
        self.rounds=QSpinBox();self.rounds.setRange(0,2);self.rounds.setValue(1)
        self.calls=QSpinBox();self.calls.setRange(1,10000);self.calls.setValue(100)
        self.tokens=QSpinBox();self.tokens.setRange(1,100000000);self.tokens.setValue(1000000)
        self.words=QSpinBox();self.words.setRange(200,20000);self.words.setValue(owner.state.project.target_chapter_words)
        for name,field in [('分卷',self.volume),('起始章',self.start),('最大章节数',self.count),('目标字数',self.words),('每章自动修订上限',self.rounds),('实际请求次数上限（含重试）',self.calls),('token 预留上限（非精确费用）',self.tokens)]:form.addRow(name,field)
        self.import_drafts=QCheckBox('明确复制范围内已有手工草稿到工作分支（原稿保留）');layout.addWidget(self.import_drafts)
        self.advice=QPlainTextEdit();self.advice.setPlaceholderText('全局创作建议');self.advice.setMaximumHeight(65);layout.addWidget(self.advice)
        self.per_chapter=QPlainTextEdit();self.per_chapter.setPlaceholderText('指定章节建议，每行例如：5:安排人物见面');self.per_chapter.setMaximumHeight(65);layout.addWidget(self.per_chapter)
        self.pick=QComboBox();layout.addWidget(self.pick)
        row=QHBoxLayout();root.addLayout(row)
        buttons=[('新建并开始',self.create),('暂停',lambda:self.control('pause')),('继续/重试',self.resume),('终止',lambda:self.control('cancel')),('追加预算',self.budget),('重绑依据并复核',self.rebind),('更新建议',self.update_advice)]
        for index,(label,callback) in enumerate(buttons):
            if index==4:row=QHBoxLayout();root.addLayout(row)
            b=QPushButton(label);row.addWidget(b);b.clicked.connect(callback)
        root.addWidget(scroll,1)
        self.chapter=QComboBox();layout.addWidget(self.chapter)
        self.history=QComboBox();layout.addWidget(self.history);self.history.currentIndexChanged.connect(self.show_history)
        report_button=QPushButton('查看工作大纲、报告与记忆');layout.addWidget(report_button);report_button.clicked.connect(self.inspect)
        self.body=QPlainTextEdit();self.body.setMinimumHeight(180);layout.addWidget(self.body,1)
        row=QHBoxLayout();layout.addLayout(row)
        for label,callback in [('保存工作修改并重建后文',self.edit),('采用到所选章节',self.adopt),('处理工作记忆冲突',self.memory),('说明自检问题',self.report)]:
            b=QPushButton(label);row.addWidget(b);b.clicked.connect(callback)
        self.pick.currentIndexChanged.connect(self.display);self.chapter.currentIndexChanged.connect(self.show_body)
        self.count.valueChanged.connect(self.preview_config);self.rounds.valueChanged.connect(self.preview_config)
        self.reload()

    def preview_config(self,*args):
        if not self.pick.count():self.status.setText(f'新任务基础约 {self.count.value()*4} 次逻辑调用；含修订及最多三次请求尝试的上界约 {self.count.value()*(4+self.rounds.value()*2)*3} 次。复用已有内容时可减少；仍受实际预算限制。')

    def reload(self):
        unsaved=(getattr(self,'displayed_version',None),self.body.toPlainText()) if self.body.document().isModified() and not self.body.isReadOnly() else None
        selected=self.pick.currentData();self.pick.blockSignals(True);self.pick.clear()
        s=self.owner.repo.load(self.pid)
        for task in s.creation_tasks.values():self.pick.addItem(task.id[:8]+' · '+LABELS[task.status],task.id)
        self.pick.setCurrentIndex(self.pick.findData(selected) if selected and self.pick.findData(selected)>=0 else self.pick.count()-1)
        self.pick.blockSignals(False);self.display()
        if unsaved and unsaved[0]:self.displayed_version=unsaved[0];self.body.setPlainText(unsaved[1]);self.body.document().setModified(True)

    def current(self):
        state=self.owner.repo.load(self.pid)
        return state,state.creation_tasks.get(self.pick.currentData())

    def display(self,*args):
        selected_chapter=self.chapter.currentData()
        s,t=self.current();self.chapter.blockSignals(True);self.chapter.clear()
        if not t:self.preview_config()
        self.body.setReadOnly(bool(t and t.status in ('queued','running','pausing')))
        if t:
            self.status.setText(('已全部正式采用' if len(t.adopted)==t.spec.count else LABELS[t.status])+f' · 当前第{t.number}章/{dict(outline='规划',body='正文',review='自检',revision='修订',memory='工作记忆').get(t.step,t.step)} · 已完成 {len(t.completed)}/{t.spec.count} · 请求 {len(t.calls)}/{t.spec.max_calls} · 预留 token {sum(c.reserved_tokens for c in t.calls)}/{t.spec.max_tokens}\n'+t.reason)
            for n in sorted(t.active):self.chapter.addItem(f'第{n}章'+(' · 已采用' if n in t.adopted else ' · 工作完成' if n in t.completed else ' · 待复核'),n)
        if selected_chapter is not None and self.chapter.findData(selected_chapter)>=0:self.chapter.setCurrentIndex(self.chapter.findData(selected_chapter))
        self.chapter.blockSignals(False)
        self.history.blockSignals(True);self.history.clear()
        if t:
            for v in t.versions.values():self.history.addItem(f'第{v.number}章 · '+('未完成候选' if v.incomplete else '工作历史')+' · '+v.id[:6],v.id)
            self.history.setCurrentIndex(self.history.count()-1)
        self.history.blockSignals(False);self.show_body()

    def show_body(self,*args):
        s,t=self.current();n=self.chapter.currentData()
        self.displayed_version=t.active.get(n) if t else None
        if self.displayed_version:
            self.history.blockSignals(True);self.history.setCurrentIndex(self.history.findData(self.displayed_version));self.history.blockSignals(False)
        self.body.setPlainText(t.versions[t.active[n]].text if t and n in t.active else '')

    def show_history(self,*args):
        s,t=self.current();id=self.history.currentData()
        if t and id in t.versions:
            self.chapter.blockSignals(True);self.chapter.setCurrentIndex(self.chapter.findData(t.versions[id].number));self.chapter.blockSignals(False)
            self.displayed_version=id;self.body.setPlainText(t.versions[id].text)

    def safely(self,callback):
        try:callback()
        except Exception as exc:self.status.setText(str(exc))

    def create(self):
        def execute():
            if self.owner.job:raise ValueError('请等待当前操作结束')
            self.owner.stash()
            mapping={}
            for line in self.per_chapter.toPlainText().splitlines():
                if line.strip():
                    number,text=line.replace('：',':',1).split(':',1);mapping[int(number)]=text
            state=self.owner.repo.load(self.pid)
            spec=TaskSpec(import_drafts=self.import_drafts.isChecked(),volume=self.volume.value(),start=self.start.value(),count=self.count.value(),target_words=self.words.value(),max_rounds=self.rounds.value(),max_calls=self.calls.value(),max_tokens=self.tokens.value(),advice=self.advice.toPlainText(),chapter_advice=mapping)
            result=self.tasks.create(self.pid,state.version,spec)
            self.owner.state=result;self.reload();self.pick.setCurrentIndex(self.pick.findData(list(result.creation_tasks)[-1]));self.resume()
        self.safely(execute)

    def resume(self):
        def execute():
            if self.body.document().isModified():raise ValueError('请先保存工作修改再继续任务')
            if self.owner.job:raise ValueError('请等待当前操作结束')
            s,t=self.current()
            if not t:return
            unknown=any(not c.published and not c.acknowledged for c in t.calls)
            if unknown and QMessageBox.question(self,'未知请求结果','上次请求可能已计费。重试可能重复收费，是否继续？')!=QMessageBox.StandardButton.Yes:return
            tid=t.id;self.owner.creation_running_id=tid
            def done():self.reload()
            def success(state):self.owner.state=state;self.owner.refresh()
            self.owner.submit(lambda service:ChapterCreationWorkflow(service).run(self.pid,tid,lambda text:self.owner.job.progress.emit(text),retry_unknown=unknown),success,done=done,message='连续创作已到安全停止点，请查看任务状态。',operation='creation')
            if self.owner.job:
                self.body.setReadOnly(True);self.status.setText('任务启动中，可随时请求暂停或终止。')
                self.owner.job.progress.connect(self.live_progress)
        self.safely(execute)

    def live_progress(self,message):
        self.reload();self.status.setText(message+' · 工作内容未正式采用')

    def control(self,command):
        self.safely(lambda:(self.tasks.control(self.pid,self.pick.currentData(),command),self.reload()))
    def budget(self):
        self.safely(lambda:(self.tasks.extend_budget(self.pid,self.pick.currentData(),self.calls.value(),self.tokens.value()),self.reload()))
    def rebind(self):
        if QMessageBox.question(self,'重新绑定','重新绑定正式资料和模型会使未采用后文需要复核。确认？')==QMessageBox.StandardButton.Yes:
            self.safely(lambda:(self.tasks.rebind(self.pid,self.pick.currentData()),self.reload()))
    def update_advice(self):
        def execute():
            mapping={}
            for line in self.per_chapter.toPlainText().splitlines():
                if line.strip():
                    n,text=line.replace('：',':',1).split(':',1);mapping[int(n)]=text
            self.tasks.update_advice(self.pid,self.pick.currentData(),self.advice.toPlainText(),mapping);self.reload()
        self.safely(execute)
    def edit(self):
        def execute():
            s,t=self.current();n=self.chapter.currentData();id=getattr(self,'displayed_version',None) or t.active.get(n)
            if not id:raise ValueError('请先选择工作候选')
            n=t.versions[id].number
            self.tasks.edit(self.pid,s.version,t.id,n,self.body.toPlainText(),id);self.body.document().setModified(False);self.reload()
        self.safely(execute)
    def adopt(self):
        def execute():
            if self.body.document().isModified():raise ValueError('请先保存工作修改再采用')
            s,t=self.current();n=self.chapter.currentData()
            if getattr(self,'displayed_version',None)!=t.active.get(n):raise ValueError('请先选择当前工作版本，历史版本需保存修改并重新复核')
            if n is None:return
            if QMessageBox.question(self,'正式采用','确认将连续前缀及匹配记忆采用为正式内容？')!=QMessageBox.StandardButton.Yes:return
            result=self.tasks.adopt(self.pid,s.version,t.id,list(range(t.spec.start+len(t.adopted),n+1)))
            self.owner.state=result;self.owner.refresh();self.reload()
        self.safely(execute)
    def inspect(self):
        s,t=self.current();n=self.chapter.currentData() or (t.number if t else None)
        if not t:return
        report=t.reports.get(n,{});memory=t.memories.get(n,{}).get('data',{})
        paragraphs=['工作大纲：'+t.outlines.get(n,''),'检查摘要：'+report.get('output',{}).get('summary','暂无')]
        for issue in report.get('output',{}).get('issues',[]):
            paragraphs.extend(['问题：'+issue['explanation'],'候选位置：'+issue['location'],'建议：'+issue['suggestion']])
            paragraphs.extend('依据 '+e['source']+'：'+e['quote'] for e in issue['evidence'])
        paragraphs+=['作者说明：'+report.get('author_reason',''),'工作记忆摘要：'+memory.get('summary','暂无')]
        paragraphs.extend('人物 '+p['name']+'：'+p['state'] for p in memory.get('characters',[]))
        paragraphs+=memory.get('events',[])+memory.get('timeline',[])+memory.get('conflicts',[])
        dialog=QDialog(self);dialog.setWindowTitle('工作依据与报告');dialog.resize(700,500)
        layout=QVBoxLayout(dialog);editor=QPlainTextEdit('\n\n'.join(paragraphs));editor.setReadOnly(True);layout.addWidget(editor);dialog.exec()

    def report(self):
        def execute():
            s,t=self.current();report=t.reports.get(t.number)
            if not report:raise ValueError('当前没有自检报告')
            description='；'.join(i['explanation'] for i in report['output']['issues'])
            reason,ok=QInputDialog.getText(self,'自检问题人工判断',description+'。请说明有意安排或处理理由；如需修改请取消并编辑正文：')
            if ok:self.tasks.accept_chapter_report(self.pid,t.id,t.number,reason);self.reload()
        self.safely(execute)
    def memory(self):
        def execute():
            s,t=self.current();record=t.memories.get(t.number)
            if not record:raise ValueError('当前没有记忆冲突候选')
            reason,ok=QInputDialog.getText(self,'人工处理工作记忆','请先核对正文及事实；冲突：'+'；'.join(record['data']['conflicts'])+'。填写接受这些事实的理由，或取消并编辑正文：')
            if ok:self.tasks.review_memory(self.pid,t.id,t.number,reason);self.reload()
        self.safely(execute)
    def closeEvent(self,event):
        if self.owner.job and self.owner.runtime.operation=='creation':
            self.control('pause');self.status.setText('已请求暂停，请等待当前请求结束后再关闭。');event.ignore()
        else:event.accept()

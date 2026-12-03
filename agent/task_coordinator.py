"""Short snapshot transactions are separate from the long execution lease."""
from filelock import FileLock,Timeout
from storage.repository import ConflictError

class TaskPaused(Exception): pass

class TaskCoordinator:
    def __init__(self,repo):self.repo=repo
    def mutate(self,pid,change):
        with FileLock(str(self.repo.project_path(pid)/'.task-state.lock'),timeout=5):
            state=self.repo.load(pid)
            change(state)
            return self.repo.save(state,state.version)
    def lease(self,pid):
        lock=FileLock(str(self.repo.project_path(pid)/'.project-operation.lock'))
        try:lock.acquire(timeout=0)
        except Timeout:raise ValueError('该项目已有连续创作任务正在执行') from None
        return lock
    def control(self,pid,tid,command):
        def change(state):
            task=state.creation_tasks[tid]
            if task.status in ('completed','cancelled'):return
            task.control=command;task.control_sequence+=1
            if command=='pause':task.status='pausing' if task.status=='running' else 'paused'
            elif command=='cancel':
                task.status='cancelled';task.reason='作者终止任务；已保存工作内容保留'
        return self.mutate(pid,change)


def guard_manual(state,number=None):
    for task in state.creation_tasks.values():
        if task.status in ('queued','running','pausing'):raise ValueError('请先暂停连续创作任务再进行手动修改')
        if number is not None and task.status!='cancelled' and task.spec.start<=number<task.spec.start+task.spec.count and number not in task.adopted:
            raise ValueError('该章节由工作分支预留，请在任务窗口编辑或先终止任务')

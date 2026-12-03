"""Physical-attempt accounting; ambiguous requests keep their reservation."""
import os
from models.creation import ModelCallRecord
from memory.budget import request_cost,ensure_budget
from agent.task_coordinator import TaskPaused

class TaskBudget:
    def __init__(self,coordinator,pid,tid,step_key):
        self.coordinator=coordinator;self.pid=pid;self.tid=tid;self.step_key=step_key
    def before(self,kind,context,schema=None):
        ensure_budget(kind,context,schema)
        reserve=request_cost(kind,context,schema)+int(os.getenv('NOVEL_OUTPUT_TOKENS','6000'))
        record=ModelCallRecord(step_key=self.step_key,reserved_tokens=reserve)
        def change(state):
            task=state.creation_tasks[self.tid]
            if task.control or task.status=='cancelled':raise TaskPaused('作者请求暂停或终止')
            if len(task.calls)>=task.spec.max_calls or sum(c.reserved_tokens for c in task.calls)+reserve>task.spec.max_tokens:raise TaskPaused('任务调用或 token 预留预算不足')
            task.calls.append(record)
        self.coordinator.mutate(self.pid,change)
        return record.id
    def after(self,id,usage=None,error=False):
        def change(state):
            record=next(c for c in state.creation_tasks[self.tid].calls if c.id==id)
            record.status='error' if error else 'returned';record.usage=usage or {}
            actual=record.usage.get('total_tokens') or (record.usage.get('input_tokens',record.usage.get('prompt_tokens',0))+record.usage.get('output_tokens',record.usage.get('completion_tokens',0)))
            record.reserved_tokens=max(record.reserved_tokens,actual)
        self.coordinator.mutate(self.pid,change)

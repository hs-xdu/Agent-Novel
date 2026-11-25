import json
import os
import tiktoken
from prompts import SYSTEM, TASKS


def request_cost(task, context, schema=None, api_mode='responses'):
    instruction=SYSTEM+'\n'+TASKS[task]
    if schema is not None:
        instruction+='\n只输出 JSON，必须符合此 schema：'+json.dumps(schema.model_json_schema(),ensure_ascii=False)
    return 2*len(tiktoken.get_encoding('cl100k_base').encode(instruction+context,disallowed_special=()))


def input_budget():
    return int(os.getenv('NOVEL_CONTEXT_TOKENS','24000'))-int(os.getenv('NOVEL_OUTPUT_TOKENS','6000'))


def budget_details(task, context, schema=None):
    cost = request_cost(task, context, schema)
    total = int(os.getenv('NOVEL_CONTEXT_TOKENS', '24000'))
    output = int(os.getenv('NOVEL_OUTPUT_TOKENS', '6000'))
    lines = [f'任务：{task}', f'本地估算输入：{cost} tokens',
             f'可用输入预算：{total-output} tokens', f'总上下文预算：{total} tokens',
             f'预留输出：{output} tokens', f'超出预算：{max(0,cost-(total-output))} tokens',
             '估算方式：cl100k_base × 2；不是服务商实际计数。', '本地检查，未发送模型请求。']
    try:
        data = json.loads(context)
    except (ValueError,TypeError): data = None
    if isinstance(data,dict):
        encoder = tiktoken.get_encoding('cl100k_base')
        labels={'parents':'正式大纲','settings':'必要设定','character_states':'最新人物状态',
                'history':'历史摘要','candidate':'待审阅候选','roadmap':'正式分卷规划',
                'coverage':'资料范围说明','project':'项目资料','body':'正文'}
        parts = [(labels[k],2*len(encoder.encode(json.dumps(v,ensure_ascii=False),disallowed_special=())))
                 for k,v in data.items() if k in labels]
        lines.extend(f'{label}：约 {value} tokens' for label,value in sorted(parts,key=lambda item:-item[1]))
    return '\n'.join(lines)


def ensure_budget(task, context, schema=None):
    from llm.errors import ModelError
    if input_budget()<1 or request_cost(task,context,schema)>input_budget():
        raise ModelError('必要资料超过本地上下文预算，请查看明细后精简规划或调整预算',
                         code='budget',details=budget_details(task,context,schema))

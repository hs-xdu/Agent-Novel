"""In-memory v1/v2 compatibility with the current v3 schema. Opening a project never rewrites its snapshots."""
def upgrade(data):
    version = data.get('schema_version', 1)
    if version not in (1, 2, 3): raise ValueError('不支持的项目数据版本')
    return {**data, 'schema_version': 3}

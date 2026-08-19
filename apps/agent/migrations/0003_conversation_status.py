"""Conversation.status 扩展 Lead 编排状态机（plan §8.5）。

DB 层仍是 varchar(16)，仅 choices 扩展（planning/approved/executing/done/
cancelled），存量行保持 active 不迁移，零数据变更。
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('llm', '0002_conversation_agent'),
    ]

    operations = [
        migrations.AlterField(
            model_name='conversation',
            name='status',
            field=models.CharField(
                choices=[
                    ('active', '进行中'),
                    ('closed', '已关闭'),
                    ('planning', '计划待确认'),
                    ('approved', '计划已确认'),
                    ('executing', '执行循环中'),
                    ('done', '已完成'),
                    ('cancelled', '已取消'),
                ],
                default='active',
                max_length=16,
            ),
        ),
    ]

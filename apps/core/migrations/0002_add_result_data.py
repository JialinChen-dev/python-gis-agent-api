from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="taskresult",
            name="result_data",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]

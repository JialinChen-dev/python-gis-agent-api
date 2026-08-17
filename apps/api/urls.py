from django.urls import include, path

# L2 接口层：智能体（对话/解析/精修）
urlpatterns = [
    path("llm/", include("apps.api.v1.agent.urls")),
]

# L2 接口层：11 个算法模块（process/preview/tasks/cleanup）
MODULES = (
    "atmos_trace",
    "black_water",
    "clip_connectfunc",
    "est_ph",
    "forest_land_optics",
    "leg_ena",
    "leg_occupy_land",
    "leg_tsm",
    "sea_ea",
    "vgt_des",
    "water_auto",
)

for module in MODULES:
    urlpatterns.append(
        path(f"{module}/", include(f"apps.api.v1.modules.{module}.urls"))
    )

SPATIAL_APPS = {
    "leg_occupy_land", "sea_ea", "leg_ena", "black_water",
    "est_ph", "forest_land_optics", "vgt_des", "leg_tsm",
    "clip_connectfunc", "atmos_trace", "water_auto",
    "imagery",
}


class SpatialRouter:
    def db_for_read(self, model, **hints):
        if model._meta.app_label in SPATIAL_APPS:
            return "spatial"
        return "default"

    def db_for_write(self, model, **hints):
        if model._meta.app_label in SPATIAL_APPS:
            return "spatial"
        return "default"

    def allow_relation(self, obj1, obj2, **hints):
        return True

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label in SPATIAL_APPS:
            return db == "spatial"
        return db == "default"

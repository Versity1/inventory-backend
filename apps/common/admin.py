from django.apps import apps
from django.contrib import admin


class ReadOnlyBusinessAdmin(admin.ModelAdmin):
    """Staff can inspect evidence; business writes always use authorized command APIs."""

    actions = None
    list_per_page = 50

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]


for model in apps.get_models():
    if model._meta.app_label in {
        "organizations",
        "catalog",
        "taxation",
        "documents",
        "accounting",
        "inventory",
        "audit",
        "integrations",
        "reporting",
        "common",
    } and not admin.site.is_registered(model):
        admin.site.register(model, ReadOnlyBusinessAdmin)

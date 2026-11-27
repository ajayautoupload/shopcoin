from django.urls import path
from . import views

app_name = 'core'
urlpatterns = [
    path('', views.home, name='home'),
    path('app/', views.pwa_start, name='pwa_start'),
    path('manifest.webmanifest', views.pwa_manifest, name='pwa_manifest'),
    path('service-worker.js', views.pwa_service_worker, name='pwa_service_worker'),
    path('preferences/language/', views.set_language_preference, name='set_language_preference'),
    path('preferences/translations/', views.translation_catalogue, name='translation_catalogue'),
]

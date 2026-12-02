"""
URL configuration for chinese_site project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path
from lessons import dictionary, reading_views, review_views
from lessons import views as lesson_views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', reading_views.home, name='home'),
    path('search/', reading_views.search, name='search'),
    path('lookup/', dictionary.lookup, name='word-lookup'),
    path('review/', review_views.review, name='review'),
    path('review/undo/', review_views.review_undo, name='review-undo'),
    path('review/settings/', review_views.review_settings, name='review-settings'),
    path('review/<int:card_id>/', review_views.review_answer, name='review-answer'),
    path('cards/<int:card_id>/toggle/', review_views.card_toggle, name='card-toggle'),
    path('progress/', lesson_views.progress, name='progress'),
    path('journal/', lesson_views.journal_list, name='journal-list'),
    path('journal/new/', lesson_views.journal_save, name='journal-create'),
    path('journal/<int:pk>/', lesson_views.journal_detail, name='journal-detail'),
    path('journal/<int:pk>/edit/', lesson_views.journal_save, name='journal-edit'),
    path('lessons/', reading_views.lesson_list, name='lesson-list'),
    path('lessons/<int:pk>/', reading_views.lesson_detail, name='lesson-detail'),
    path('words/', reading_views.word_list, name='word-list'),
    path('words/<int:pk>/', reading_views.word_detail, name='word-detail'),
    path('practice/', lesson_views.practice, name='practice'),
    path('chat/', lesson_views.chat, name='chat'),
    path('chat/warm/', lesson_views.chat_warm, name='chat-warm'),
    path('chat/transcribe/', lesson_views.chat_transcribe, name='chat-transcribe'),
    path('chat/send/', lesson_views.chat_send, name='chat-send'),
    path('words/sync-anki/', lesson_views.word_sync_anki, name='word-sync-anki'),
    path('words/export.csv', lesson_views.word_export, name='word-export'),
    path('sources/new/', lesson_views.source_create, name='source-create'),
    path('lessons/new/', lesson_views.lesson_create, name='lesson-create'),
    path('lessons/import/', lesson_views.lesson_import, name='lesson-import'),
    path('lessons/import/<str:job_id>/', lesson_views.lesson_import_status, name='lesson-import-status'),
    path('lessons/<int:pk>/edit/', lesson_views.lesson_edit, name='lesson-edit'),
]

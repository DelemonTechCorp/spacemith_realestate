from django.urls import path
from . import views
from django.views.generic import RedirectView


urlpatterns = [
    path(
    'off-plan/',
    RedirectView.as_view(
        pattern_name='properties:offplan_properties',
        permanent=True,
        query_string=True
    ),
    name='offplan_redirect'
),
    
     # ── CORE PAGES ──────────────────────────────────────────
    path('',                views.home,           name='home'),
    path('contact/',        views.contact,        name='contact'),
    path('about/',          views.about,          name='about'),
    path('careers/',        views.careers,        name='careers'),
    
     # ── AJAX FORMS ───────────────────────────────────────────
    path('quick-enquiry/',  views.quick_enquiry,  name='quick_enquiry'),  # NEW

    
    # ── NEWSLETTER ───────────────────────────────────────────
    path('subscribe-newsletter/', views.subscribe_newsletter, name='subscribe_newsletter'),
    
    path('privacy-policy/', views.privacy_policy, name='privacy-policy'),
    path('faq/', views.faq, name='faq'),
    #  path('robots.txt', views.robots_txt, name='robots_txt'), 
    path("mortgage-calculator/", views.MortgageCalculatorView.as_view(), name="mortgage_calculator"),
    # path("mortgage-calculator/", views.mortgage_calculator, name="mortgage_calculator"),             function based view
]
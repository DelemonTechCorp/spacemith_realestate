from django.urls import path, re_path
from . import views

app_name = 'properties'

urlpatterns = [

    # ───────── ALL PROPERTIES ─────────
    path('', views.property_list, name='property_list'),
    path('page/<int:page>/', views.property_list, name='property_list_page'),

    # ───────── CITY ─────────
    path('city/<slug:city>/', views.property_list, name='property_list_city'),
    path('city/<slug:city>/page/<int:page>/', views.property_list, name='property_list_city_page'),
    path('city/<slug:city>/<slug:unit_type>/page/<int:page>/', views.property_list, name='property_list_city_unit_type_page'),
    path('city/<slug:city>/<slug:unit_type>/', views.property_list, name='property_list_city_unit_type'),

    # ───────── TYPE ─────────
    path('type/<slug:ptype>/page/<int:page>/', views.property_list, name='property_list_type_page'),
    path('type/<slug:ptype>/', views.property_list, name='property_list_type'),

    # ───────── READY / OFF-PLAN ─────────
    path('ready/', views.ready_properties, name='ready_properties'),
    path('ready/page/<int:page>/', views.ready_properties, name='ready_properties_page'),

    path('off-plan/', views.offplan_properties, name='offplan_properties'),
    # NEW: page 2+ of the all-cities off-plan list (must sit above the <city> routes)
   path('off-plan/page/<int:page>/', views.offplan_properties, name='offplan_properties_page'),
    path('off-plan/<slug:city>/', views.offplan_properties, name='offplan_properties_city'),
    path('off-plan/<slug:city>/page/<int:page>/', views.offplan_properties, name='offplan_properties_city_page'),

    # ───────── MAP ─────────
    path('map/', views.property_map, name='property_map'),

    # ───────── DEVELOPERS ─────────
    path('developers/', views.developer_list, name='developer_list'),
    re_path(r'^developers/(?P<slug>[\w-]+)/N/A$', views.developer_detail_redirect, name='developer_detail_na_redirect_no_slash'),
    re_path(r'^developers/(?P<slug>[\w-]+)/N/A/$', views.developer_detail_redirect, name='developer_detail_na_redirect'),
    path('developers/<slug:slug>/page/<int:page>/', views.developer_detail, name='developer_detail_page'),
    path('developers/<slug:slug>/', views.developer_detail, name='developer_detail'),

    # ───────── AREAS ─────────
    path('areas/', views.district_list, name='district_list'),
    path('areas/<slug:slug>/page/<int:page>/', views.district_detail, name='district_detail_page'),
    path('areas/<slug:slug>/', views.district_detail, name='district_detail'),

    # ───────── LANDING PAGES ─────────
    path('ellington-new-launch-dubai/', views.ellington, name='ellington'),
    path('azizi-florence/', views.azizi_florence, name='aziziflorence'),
    path('valley-by-emaar-dubai/', views.valley_by_emaar, name='valley_by_emaar'),
    path('seefa-by-alef-sharjah/', views.seefa_by_alef, name='seefa_by_alef'),
    path('binghatti-starfall-al-jaddaf/', views.binghatti_starfall, name='binghatti_starfall'),
<<<<<<< HEAD
    path("shahrukhz-residences/", views.shahrukhz, name="shahrukhz"),
    path("kore-by-imtiaz/", views.kure, name="kure"),
    path('greenwoods-by-aldar/', views.greenwoods, name='greenwoods'),
    path('palm-springs-by-nakheel/', views.palmsprings, name='palmsprings'),
    path('the-arts-district-by-binghatti/', views.artsdistrict, name='artsdistrict'), 
    path('the-grounds-by-aldar/', views.thegrounds, name='thegrounds'),
    path('townhouses-and-villas-in-uae/', views.townhouses_villas_uae, name='townhouses_villas_uae'),
    path('es/townhouses-and-villas-in-uae/', views.townhouses_villas_uae_es, name='townhouses_villas_uae_es'),
    path('fr/townhouses-and-villas-in-uae/', views.townhouses_villas_uae_fr, name='townhouses_villas_uae_fr'),
    path('ar/townhouses-and-villas-in-uae/', views.townhouses_villas_uae_ar, name='townhouses_villas_uae_ar'),
    path('luxury-apartments-uae/', views.luxury_apartments_uae, name='luxury_apartments_uae'),
    path('es/luxury-apartments-uae/', views.luxury_apartments_uae_es, name='luxury_apartments_uae_es'),
    path('fr/luxury-apartments-uae/', views.luxury_apartments_uae_fr, name='luxury_apartments_uae_fr'),
    path('ar/luxury-apartments-uae/', views.luxury_apartments_uae_ar, name='luxury_apartments_uae_ar'),
    
=======
    path('shahrukhz-residences/', views.shahrukhz, name='shahrukhz'),
>>>>>>> 43d964a (done)

    # ───────── PROPERTY DETAIL: MUST BE LAST ─────────
    re_path(r'^(?P<slug>[\w\-/]+?)/?$', views.property_detail, name='property_detail'),
]
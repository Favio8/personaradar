from fastapi import APIRouter

from app.api.routes.desktop_delivery import router as desktop_delivery_router
from app.api.routes.health import router as health_router
from app.api.routes.member_auth import identity_router as member_identity_router
from app.api.routes.member_library import router as member_library_router
from app.api.routes.member_portal import router as member_portal_router
from app.api.routes.radar import router as radar_router
from app.api.routes.research_directions import router as research_directions_router
from app.api.routes.research_updates import member_router as member_research_updates_router
from app.api.routes.topics import personal_router as personal_topics_router
from app.api.routes.workspace_settings import router as workspace_settings_router
from app.api.routes.zotero import router as zotero_router


def build_api_router(*, single_user_mode: bool) -> APIRouter:
    router = APIRouter()
    for common in (
        health_router,
        member_identity_router,
        member_portal_router,
        member_library_router,
        zotero_router,
        member_research_updates_router,
    ):
        router.include_router(common)
    if single_user_mode:
        router.include_router(research_directions_router)
        router.include_router(workspace_settings_router)
        router.include_router(radar_router)
        router.include_router(desktop_delivery_router)
        router.include_router(personal_topics_router)
        return router

    from app.api.routes.admin_alerts import router as admin_alerts_router
    from app.api.routes.admin_auth import router as admin_auth_router
    from app.api.routes.admin_jobs import router as admin_jobs_router
    from app.api.routes.admin_lab_directions import router as admin_lab_directions_router
    from app.api.routes.admin_management import router as admin_management_router
    from app.api.routes.admin_member_accounts import router as admin_member_accounts_router
    from app.api.routes.admin_profile_checks import router as admin_profile_checks_router
    from app.api.routes.admin_supervisor import router as admin_supervisor_router
    from app.api.routes.hot import build_budget_router
    from app.api.routes.hot import build_router as build_hot_router
    from app.api.routes.lab_knowledge import admin_router as admin_lab_knowledge_router
    from app.api.routes.lab_knowledge import member_router as member_lab_knowledge_router
    from app.api.routes.member_auth import router as member_auth_router
    from app.api.routes.member_lab_directions import paper_router as member_lab_papers_router
    from app.api.routes.member_lab_directions import router as member_lab_directions_router
    from app.api.routes.member_portal import organization_router as member_organization_router
    from app.api.routes.paper_insights import admin_router as admin_paper_insights_router
    from app.api.routes.paper_insights import member_router as member_paper_insights_router
    from app.api.routes.research_updates import admin_router as admin_research_updates_router
    from app.api.routes.research_updates import member_lab_router as member_lab_updates_router
    from app.api.routes.support import build_router as build_support_router
    from app.api.routes.topics import admin_router as admin_topics_router
    from app.api.routes.topics import member_router as member_topics_router

    for organization in (
        admin_auth_router,
        admin_jobs_router,
        admin_management_router,
        admin_member_accounts_router,
        admin_profile_checks_router,
        admin_supervisor_router,
        admin_alerts_router,
        admin_lab_directions_router,
        admin_lab_knowledge_router,
        member_auth_router,
        member_organization_router,
        member_paper_insights_router,
        admin_paper_insights_router,
        research_directions_router,
        admin_research_updates_router,
        member_lab_updates_router,
        member_lab_directions_router,
        member_lab_knowledge_router,
        member_lab_papers_router,
        admin_topics_router,
        member_topics_router,
        build_hot_router(member=False),
        build_hot_router(member=True),
        build_budget_router(),
        build_support_router("member"),
        build_support_router("admin"),
        build_support_router("agent"),
    ):
        router.include_router(organization)
    return router

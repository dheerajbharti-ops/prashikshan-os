"""Which help topic belongs to which page. The "?" in the top bar sends the page's URL
name here; the first topic slug in the list that exists for the reader is opened.

Exact names win over a whole namespace ("planner:*"). Every page of every app must
resolve to at least one slug: `guide/tests` checks that against the real URL table.
"""

PAGE_TOPICS = {
    # core
    "home": ["home"],
    "notifications": ["notifications", "home"],
    "password_change": ["account", "home"],
    "password_forgotten": ["account"],
    "account": ["preferences", "account", "home"],
    "account_mode": ["preferences", "account"],
    "appearance_css": ["appearance", "settings"],
    "no_access": ["account"],
    "login": ["account"],
    "login_local": ["account"],
    "logout": ["account"],
    "healthz": ["health"],
    "brand_media": ["settings"],
    "oidc_authentication_init": ["account"],
    "oidc_authentication_callback": ["account"],
    # planner and tasks
    "planner:*": ["planner"],
    "tasks:*": ["tasks"],
    "tasks:approvals": ["approvals", "tasks"],
    "tasks:transfer_decide": ["approvals", "tasks"],
    "tasks:stale": ["stale", "tasks"],
    "tasks:stale_reassign": ["stale", "tasks"],
    # courses
    "courses:*": ["courses", "timetable"],
    "courses:timetable": ["timetable", "courses"],
    "courses:catalogue": ["catalogue", "courses"],
    "courses:catalogue_link": ["catalogue", "courses"],
    "courses:catalogue_mapping": ["catalogue", "courses"],
    "courses:catalogue_topics": ["catalogue", "courses"],
    "courses:catalogue_topic_new": ["catalogue", "courses"],
    "courses:catalogue_topic_edit": ["catalogue", "courses"],
    "courses:catalogue_topic_delete": ["catalogue", "courses"],
    "courses:catalogue_group_new": ["catalogue", "courses"],
    "courses:catalogue_group_edit": ["catalogue", "courses"],
    "courses:catalogue_group_delete": ["catalogue", "courses"],
    # capacity and batches
    "capacity:*": ["capacity"],
    "capacity:dashboard": ["dashboard", "capacity"],
    "capacity:development": ["development", "capacity"],
    "capacity:development_person": ["development", "capacity"],
    "capacity:development_export": ["development", "capacity"],
    "capacity:leave": ["leave", "capacity"],
    "capacity:leave_new": ["leave", "capacity"],
    "capacity:leave_edit": ["leave", "capacity"],
    "capacity:leave_delete": ["leave", "capacity"],
    "batches:*": ["batches"],
    "batches:onboarding": ["onboarding", "batches"],
    "batches:onboarding_export": ["onboarding", "batches"],
    "batches:onboarding_sync": ["onboarding", "batches"],
    "batches:onboarding_lab": ["lab-access", "onboarding", "batches"],
    "batches:student_lab_name": ["batches"],
    # imports
    "ingest:*": ["import"],
    "ingest:pack": ["data-pack", "import"],
    "ingest:pack_export": ["data-pack", "import"],
    # admin console
    "ops:*": ["admin"],
    "ops:setup": ["setup", "admin"],
    "ops:setup_step": ["setup", "admin"],
    "ops:setup_dismiss": ["setup", "admin"],
    "ops:settings": ["settings", "admin"],
    "ops:settings_section": ["settings", "admin"],
    "ops:settings_identity": ["identity", "settings", "admin"],
    "ops:settings_appearance": ["appearance", "settings", "admin"],
    "ops:holiday_delete": ["settings", "admin"],
    "ops:users": ["users", "admin"],
    "ops:user_new": ["users", "admin"],
    "ops:user": ["users", "admin"],
    "ops:user_reset_password": ["users", "admin"],
    "ops:user_unlock": ["users", "admin"],
    "ops:slips": ["users", "admin"],
    "ops:password_request_dismiss": ["users", "admin"],
    "ops:groups": ["groups", "admin"],
    "ops:group_delete": ["groups", "admin"],
    "ops:audit": ["audit", "admin"],
    "ops:audit_detail": ["audit", "admin"],
    "ops:audit_export": ["audit", "admin"],
    "ops:health": ["health", "admin"],
    "ops:certificate": ["certificate", "admin"],
    "ops:certificate_organisation": ["certificate", "admin"],
    "ops:certificate_builtin": ["certificate", "admin"],
    "ops:certificate_plain_http": ["certificate", "admin"],
    "ops:certificate_cancel": ["certificate", "admin"],
    "ops:certificate_root": ["certificate", "account"],
    "ops:certificate_trust": ["certificate", "account"],
    "ops:certificate_it_note": ["certificate", "admin"],
    "ops:updates": ["updates", "admin"],
    "ops:updates_upload": ["updates", "admin"],
    "ops:updates_check": ["updates", "admin"],
    "ops:updates_apply": ["updates", "admin"],
    "ops:updates_rollback": ["updates", "admin"],
    "ops:updates_cancel": ["updates", "admin"],
    "ops:updates_remove": ["updates", "admin"],
    "ops:updates_download": ["updates", "admin"],
    "ops:updates_report": ["updates", "admin"],
    "ops:directory": ["directory", "groups", "admin"],
    "ops:directory_step": ["directory", "groups", "admin"],
    "ops:directory_sync": ["directory", "health", "admin"],
    "ops:backup": ["backup", "admin"],
    "ops:backup_download": ["backup", "admin"],
    "ops:backup_restore": ["backup", "admin"],
    # downloads (the offline client kit)
    "downloads:*": ["client-kit", "home"],
    # help itself
    "guide:*": ["using-help"],
    "guide:licence": ["licence", "using-help"],
    "guide:about": ["licence", "using-help"],
    "guide:edit": ["help-editor", "using-help"],
    "guide:edit_new": ["help-editor", "using-help"],
    "guide:edit_topic": ["help-editor", "using-help"],
    "guide:edit_delete": ["help-editor", "using-help"],
    "guide:seed": ["help-editor", "using-help"],
}

# Slugs that are routes under /help/ and so cannot be topic slugs.
RESERVED_SLUGS = {"about", "tour", "edit"}


def slugs_for(page_key):
    """Topic slugs to try for a page's URL name, best first. [] when the page is unknown."""
    page_key = str(page_key or "")
    if page_key in PAGE_TOPICS:
        return PAGE_TOPICS[page_key]
    namespace = page_key.split(":", 1)[0] if ":" in page_key else ""
    return PAGE_TOPICS.get(f"{namespace}:*", []) if namespace else []

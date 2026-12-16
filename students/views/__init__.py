# Student views
from .students import (
    index,
    student_create,
    student_edit,
    student_delete,
    student_detail,
    student_detail_pdf,
    student_create_account,
    student_reset_password,
    student_add_guardian,
    student_remove_guardian,
    student_set_primary_guardian,
    student_update_guardian_relationship,
    student_add_sibling,
    student_remove_sibling,
    sibling_search,
)

from .leaving import student_leave, student_readmit, student_report_card_on_leaving

# Guardian views
from .guardians import (
    guardian_index,
    guardian_create,
    guardian_edit,
    guardian_delete,
    guardian_search,
)

# Guardian account views
from .accounts import (
    guardian_detail,
    send_invitation as guardian_send_invitation,
    share_invitation as guardian_share_invitation,
    resend_invitation as guardian_resend_invitation,
    cancel_invitation as guardian_cancel_invitation,
    accept_invitation as guardian_accept_invitation,
    deactivate_account as guardian_deactivate_account,
    activate_account as guardian_activate_account,
    reset_password as guardian_reset_password,
)

# Bulk import/export views
from .bulk_import import (
    bulk_import,
    bulk_import_confirm,
    bulk_import_template,
    bulk_export,
)

# Promotion views
from .promotion import (
    promotion,
    promotion_detail,
    promotion_process,
    promotion_revert,
    promotion_follow_moves,
)

# House views
from .houses import (
    house_index,
    house_create,
    house_edit,
    house_delete,
    house_assign_master,
    house_remove_master,
    house_students,
    house_students_pdf,
    house_students_excel,
)

# Exeat views
from .exeat import (
    exeat_index,
    exeat_create,
    exeat_detail,
    exeat_approve,
    exeat_reject,
    exeat_depart,
    exeat_return,
    exeat_cancel,
    exeat_student_search,
    exeat_student_guardian,
    exeat_landing,
    exeat_verify,
    exeat_report,
    exeat_report_pdf,
    exeat_report_excel,
    housemaster_index,
    housemaster_assign,
    housemaster_remove,
)

__all__ = [
    # Students
    'index',
    'student_create',
    'student_edit',
    'student_delete',
    'student_detail',
    'student_leave',
    'student_readmit',
    'student_report_card_on_leaving',
    'student_detail_pdf',
    'student_create_account',
    'student_reset_password',
    'student_add_guardian',
    'student_remove_guardian',
    'student_set_primary_guardian',
    'student_update_guardian_relationship',
    'student_add_sibling',
    'student_remove_sibling',
    'sibling_search',
    # Guardians
    'guardian_index',
    'guardian_create',
    'guardian_edit',
    'guardian_delete',
    'guardian_search',
    'guardian_detail',
    'guardian_send_invitation',
    'guardian_resend_invitation',
    'guardian_cancel_invitation',
    'guardian_accept_invitation',
    'guardian_deactivate_account',
    'guardian_activate_account',
    'guardian_share_invitation',
    'guardian_reset_password',
    # Bulk import/export
    'bulk_import',
    'bulk_import_confirm',
    'bulk_import_template',
    'bulk_export',
    # Promotion
    'promotion',
    'promotion_detail',
    'promotion_process',
    'promotion_revert',
    'promotion_follow_moves',
    # Houses
    'house_index',
    'house_create',
    'house_edit',
    'house_delete',
    'house_assign_master',
    'house_remove_master',
    'house_students',
    'house_students_pdf',
    'house_students_excel',
    # Exeats
    'exeat_index',
    'exeat_create',
    'exeat_detail',
    'exeat_approve',
    'exeat_reject',
    'exeat_depart',
    'exeat_return',
    'exeat_cancel',
    'exeat_student_search',
    'exeat_student_guardian',
    'exeat_landing',
    'exeat_verify',
    'exeat_report',
    'exeat_report_pdf',
    'exeat_report_excel',
    'housemaster_index',
    'housemaster_assign',
    'housemaster_remove',
]

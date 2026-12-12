"""Shared enums equal the frontend API contract.

The expected values are literals copied from frontend/src/lib/api/types.ts (Role, StaffRole,
STAFF_ROLES, VerificationStatus), so a change on either side fails here until both agree. The
database CHECK lists are compared with the same enums in tests/integration/test_users_table.py.
"""

from app.models.enums import STAFF_ROLES, RejectionCode, Role, VerificationStatus

# frontend/src/lib/api/types.ts: `export type Role = 'student' | StaffRole;`
FRONTEND_ROLE = {"student", "super_admin", "reception_admin", "view_only"}
# frontend/src/lib/api/types.ts: `export type StaffRole = 'super_admin' | 'reception_admin' | ...`
FRONTEND_STAFF_ROLE = {"super_admin", "reception_admin", "view_only"}
# frontend/src/lib/api/types.ts: `export type VerificationStatus = 'PENDING' | 'APPROVED' | ...`
FRONTEND_VERIFICATION_STATUS = {"PENDING", "APPROVED", "REVOKED", "EXPIRED"}
# The reject-reason codes from #13. types.ts has no union for them yet: the reject sheet still
# uses local ids in frontend/src/features/verifications/verificationModel.ts. When the frontend
# adds the type (#40 / M7), copy it here.
REJECTION_CODES = {"PHOTO_UNCLEAR", "NOT_AU_ID", "NAME_MISMATCH", "PROGRAM_YEAR_MISMATCH", "OTHER"}


def test_role_matches_frontend() -> None:
    assert {role.value for role in Role} == FRONTEND_ROLE


def test_staff_roles_match_frontend() -> None:
    assert {role.value for role in STAFF_ROLES} == FRONTEND_STAFF_ROLE
    assert Role.STUDENT not in STAFF_ROLES


def test_verification_status_matches_frontend() -> None:
    assert {status.value for status in VerificationStatus} == FRONTEND_VERIFICATION_STATUS


def test_rejection_codes() -> None:
    assert {code.value for code in RejectionCode} == REJECTION_CODES

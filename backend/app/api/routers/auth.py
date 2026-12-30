"""认证路由：注册（含学号/学院/专业/姓名四字段）、登录、当前用户、学籍补齐与学生修改密码。"""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentUser, DbSession
from app.core.errors import AppError
from app.core.security import create_access_token, hash_password, verify_dummy_password, verify_password
from app.db.models import StudentProfile, User, utcnow
from app.schemas import AuthResponse, ChangePasswordInput, CompleteProfileInput, LoginInput, RegisterInput, UserOut
from app.services import audit_service, progress_service, student_profile_service

router = APIRouter(prefix="/auth", tags=["auth"])

STUDENT_NO_TAKEN_MESSAGE = "该学号已被注册，请更换学号后重试"
USERNAME_TAKEN_MESSAGE = "该用户名已被注册，请更换用户名"


def _user_out(user: User, db: DbSession) -> UserOut:
    """将 User 与当前学籍档案转换为主安全响应；不暴露密码哈希等敏感字段。"""

    profile = student_profile_service.get_profile(db, user.id)
    requires, missing, values = student_profile_service.required_fields_status(profile)
    return UserOut(
        id=user.id,
        username=user.username,
        created_at=user.created_at,
        student_no=values["student_no"],
        full_name=values["full_name"],
        college=values["college"],
        major=values["major"],
        requires_profile_completion=requires,
        missing_required_fields=missing,
    )


def _assert_student_no_available(db: DbSession, student_no: str, *, exclude_user_id: str | None = None) -> None:
    """检查归一化学号是否已被其他账号占用，重复时返回 409 student_no_taken。"""

    stmt = select(StudentProfile.user_id).where(StudentProfile.student_no == student_no)
    if exclude_user_id:
        stmt = stmt.where(StudentProfile.user_id != exclude_user_id)
    if db.scalar(stmt) is not None:
        raise AppError(409, "student_no_taken", STUDENT_NO_TAKEN_MESSAGE, {"field": "student_no"})


def _is_student_no_conflict(db: DbSession, student_no: str, username: str) -> bool:
    """并发唯一冲突后判定是否为学号冲突（用户名冲突保持既有错误语义优先）。"""

    existing_user = db.scalar(select(User.id).where(User.username == username))
    if existing_user is not None:
        return False
    return db.scalar(select(StudentProfile.user_id).where(StudentProfile.student_no == student_no)) is not None


@router.post("/register", response_model=AuthResponse, status_code=201)
def register(payload: RegisterInput, db: DbSession) -> AuthResponse:
    """注册接口 `POST /api/auth/register`（无需登录，成功返回 201）。

    请求体要求学号、学院、专业、姓名、用户名、密码六项齐全；用户名重复返回 409 `username_taken`，
    学号重复返回 409 `student_no_taken` 与明确中文提示；成功时在同一事务内创建用户与学籍档案，
    初始化六项保研进度并返回 `AuthResponse{token, user}`。
    """

    existing = db.scalar(select(User).where(User.username == payload.username))
    if existing is not None:
        raise AppError(409, "username_taken", USERNAME_TAKEN_MESSAGE)
    _assert_student_no_available(db, payload.student_no)

    now = utcnow()
    user = User(username=payload.username, password_hash=hash_password(payload.password))
    profile = StudentProfile(
        student_no=payload.student_no,
        full_name=payload.full_name,
        college=payload.college,
        major=payload.major,
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(user)
        db.flush()
        profile.user_id = user.id
        db.add(profile)
        audit_service.write_audit(
            db,
            audit_service.ACTION_STUDENT_REGISTER,
            actor_type="student",
            actor_id=user.id,
            actor_username=user.username,
            target_type="user",
            target_id=user.id,
            detail={},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _is_student_no_conflict(db, payload.student_no, payload.username):
            raise AppError(409, "student_no_taken", STUDENT_NO_TAKEN_MESSAGE, {"field": "student_no"}) from exc
        raise AppError(409, "username_taken", USERNAME_TAKEN_MESSAGE) from exc
    db.refresh(user)
    progress_service.init_progress(db, user.id)
    token = create_access_token(user.id, user.username)
    return AuthResponse(token=token, user=_user_out(user, db))


@router.post("/complete-profile", response_model=UserOut)
def complete_profile(payload: CompleteProfileInput, user: CurrentUser, db: DbSession) -> UserOut:
    """老用户学籍补齐 `POST /api/auth/complete-profile`（需登录，成功 200）。

    仅补齐当前账号缺少的学号、学院、专业、姓名；已补齐账号重复提交返回 409 `profile_already_completed`；
    学号已被其他账号占用返回 409 `student_no_taken`；旧档案其它画像字段保持不变。
    """

    profile = student_profile_service.get_profile(db, user.id)
    requires, _missing, _values = student_profile_service.required_fields_status(profile)
    if not requires:
        raise AppError(409, "profile_already_completed", "学籍信息已补齐，无需重复提交")

    _assert_student_no_available(db, payload.student_no, exclude_user_id=user.id)
    now = utcnow()
    if profile is None:
        # 新建档案时让 updated_at 略晚于 created_at，表示补齐学籍是一次有效档案更新（计入活跃行为）
        profile = StudentProfile(
            user_id=user.id,
            created_at=now - timedelta(microseconds=1),
            updated_at=now,
        )
        db.add(profile)
    else:
        profile.updated_at = now
    profile.student_no = payload.student_no
    profile.full_name = payload.full_name
    profile.college = payload.college
    profile.major = payload.major
    audit_service.write_audit(
        db,
        audit_service.ACTION_STUDENT_COMPLETE_PROFILE,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        target_type="user",
        target_id=user.id,
        detail={"fields": ["student_no", "college", "major", "full_name"]},
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        _assert_student_no_available(db, payload.student_no, exclude_user_id=user.id)
        raise AppError(409, "student_no_taken", STUDENT_NO_TAKEN_MESSAGE, {"field": "student_no"}) from exc
    db.refresh(profile)
    return _user_out(user, db)


@router.post("/login", response_model=AuthResponse)
def login(payload: LoginInput, db: DbSession) -> AuthResponse:
    """登录接口 `POST /api/auth/login`（无需登录，返回 200）。

    请求体 `LoginInput{username, password}`；用户名不存在或密码不匹配统一返回 401 `invalid_credentials`，
    不区分具体原因以避免账号枚举。未补齐学籍的老账号仍可登录，由 `requires_profile_completion` 告知前端；
    成功后补全进度项并返回 `AuthResponse{token, user}`。
    """

    user = db.scalar(select(User).where(User.username == payload.username.strip()))
    if user is None:
        verify_dummy_password(payload.password)
        raise AppError(401, "invalid_credentials", "用户名或密码错误")
    if not verify_password(payload.password, user.password_hash):
        raise AppError(401, "invalid_credentials", "用户名或密码错误")
    progress_service.init_progress(db, user.id)
    token = create_access_token(user.id, user.username)
    return AuthResponse(token=token, user=_user_out(user, db))


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser, db: DbSession) -> UserOut:
    """当前用户接口 `GET /api/auth/me`（需登录）。

    返回 `UserOut`（含学籍四字段、`requires_profile_completion` 与缺失字段列表），前端用于加载登录态。
    """

    return _user_out(user, db)


@router.post("/change-password")
def change_password(payload: ChangePasswordInput, user: CurrentUser, db: DbSession, response: Response):
    """学生修改密码 `POST /api/auth/change-password`（需登录，成功 200 `{ok: true}`）。

    补齐学籍前后均可调用。当前密码错误返回 400 `invalid_current_password`（避免前端全局 401 登出）；
    新密码与当前密码相同返回 422 `password_unchanged`；新密码复用 PBKDF2 哈希保存，
    审计 `student.change_password` 不含任何密码。
    """

    if not verify_password(payload.current_password, user.password_hash):
        raise AppError(400, "invalid_current_password", "当前密码不正确")
    if payload.new_password == payload.current_password:
        raise AppError(422, "password_unchanged", "新密码不能与当前密码相同")
    user.password_hash = hash_password(payload.new_password)
    user.updated_at = utcnow()
    audit_service.write_audit(
        db,
        audit_service.ACTION_STUDENT_CHANGE_PASSWORD,
        actor_type="student",
        actor_id=user.id,
        actor_username=user.username,
        target_type="user",
        target_id=user.id,
        detail={},
    )
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}

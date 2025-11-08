import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, Any

from flask import Blueprint, request, jsonify, current_app, session
from werkzeug.security import generate_password_hash, check_password_hash
import jwt

from backend.database import db
from backend.models import User
from backend.utils.security import generate_secure_token, verify_secure_token

auth_bp = Blueprint('auth', __name__, url_prefix='/auth')

logger = logging.getLogger(__name__)


class AuthService:
    def __init__(self, secret_key: str, token_expiration_minutes: int = 60):
        self.secret_key = secret_key
        self.token_expiration = timedelta(minutes=token_expiration_minutes)

    def register_user(self, username: str, email: str, password: str) -> Dict[str, Any]:
        if User.query.filter((User.username == username) | (User.email == email)).first():
            logger.info(f"Registration attempt with existing username/email: {username}, {email}")
            return {"success": False, "message": "Username or email already exists."}

        hashed_password = generate_password_hash(password)
        new_user = User(username=username, email=email, password_hash=hashed_password, created_at=datetime.utcnow())
        try:
            db.session.add(new_user)
            db.session.commit()
            logger.info(f"User registered successfully: {username}")
            return {"success": True, "message": "User registered successfully."}
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error registering user {username}: {e}")
            return {"success": False, "message": "Internal server error during registration."}

    def authenticate_user(self, username_or_email: str, password: str) -> Dict[str, Any]:
        user = User.query.filter((User.username == username_or_email) | (User.email == username_or_email)).first()
        if not user:
            logger.info(f"Authentication failed: user not found {username_or_email}")
            return {"success": False, "message": "Invalid username/email or password."}

        if not check_password_hash(user.password_hash, password):
            logger.info(f"Authentication failed: incorrect password for user {username_or_email}")
            return {"success": False, "message": "Invalid username/email or password."}

        token = self._generate_token(user.id)
        logger.info(f"User authenticated successfully: {username_or_email}")
        return {"success": True, "token": token, "user_id": user.id}

    def _generate_token(self, user_id: int) -> str:
        payload = {
            "user_id": user_id,
            "exp": datetime.utcnow() + self.token_expiration,
            "iat": datetime.utcnow()
        }
        token = jwt.encode(payload, self.secret_key, algorithm="HS256")
        return token

    def verify_token(self, token: str) -> Optional[int]:
        try:
            payload = jwt.decode(token, self.secret_key, algorithms=["HS256"])
            user_id = payload.get("user_id")
            if user_id is None:
                logger.warning("Token verification failed: user_id missing in payload")
                return None
            return user_id
        except jwt.ExpiredSignatureError:
            logger.info("Token expired")
            return None
        except jwt.InvalidTokenError:
            logger.warning("Invalid token")
            return None

    def change_password(self, user_id: int, current_password: str, new_password: str) -> Dict[str, Any]:
        user = User.query.get(user_id)
        if not user:
            logger.info(f"Password change failed: user not found {user_id}")
            return {"success": False, "message": "User not found."}

        if not check_password_hash(user.password_hash, current_password):
            logger.info(f"Password change failed: incorrect current password for user {user_id}")
            return {"success": False, "message": "Current password is incorrect."}

        user.password_hash = generate_password_hash(new_password)
        try:
            db.session.commit()
            logger.info(f"Password changed successfully for user {user_id}")
            return {"success": True, "message": "Password changed successfully."}
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error changing password for user {user_id}: {e}")
            return {"success": False, "message": "Internal server error during password change."}

    def initiate_password_reset(self, email: str) -> Dict[str, Any]:
        user = User.query.filter_by(email=email).first()
        if not user:
            logger.info(f"Password reset requested for non-existent email: {email}")
            # Do not reveal that email does not exist
            return {"success": True, "message": "If the email exists, a reset link has been sent."}

        reset_token = generate_secure_token()
        user.reset_token = reset_token
        user.reset_token_expiry = datetime.utcnow() + timedelta(hours=1)
        try:
            db.session.commit()
            # Here you would send the reset token via email (omitted for brevity)
            logger.info(f"Password reset token generated for email: {email}")
            return {"success": True, "message": "If the email exists, a reset link has been sent."}
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error generating password reset token for email {email}: {e}")
            return {"success": False, "message": "Internal server error during password reset initiation."}

    def reset_password(self, reset_token: str, new_password: str) -> Dict[str, Any]:
        user = User.query.filter_by(reset_token=reset_token).first()
        if not user:
            logger.info("Password reset failed: invalid reset token")
            return {"success": False, "message": "Invalid or expired reset token."}

        if user.reset_token_expiry is None or user.reset_token_expiry < datetime.utcnow():
            logger.info("Password reset failed: expired reset token")
            return {"success": False, "message": "Invalid or expired reset token."}

        user.password_hash = generate_password_hash(new_password)
        user.reset_token = None
        user.reset_token_expiry = None
        try:
            db.session.commit()
            logger.info(f"Password reset successfully for user {user.id}")
            return {"success": True, "message": "Password has been reset successfully."}
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error resetting password for user {user.id}: {e}")
            return {"success": False, "message": "Internal server error during password reset."}

    def logout_user(self) -> None:
        session.clear()
        logger.info("User logged out and session cleared.")


auth_service = AuthService(secret_key=current_app.config.get("SECRET_KEY", "default_secret_key"))


@auth_bp.route('/register', methods=['POST'])
def register():
    data = request.get_json() or {}
    username = data.get('username', '').strip()
    email = data.get('email', '').strip().lower()
    password = data.get('password', '')

    if not username or not email or not password:
        return jsonify({"success": False, "message": "Username, email, and password are required."}), 400

    result = auth_service.register_user(username, email, password)
    status_code = 201 if result["success"] else 400
    return jsonify(result), status_code


@auth_bp.route('/login', methods=['POST'])
def login_route():
    data = request.get_json() or {}
    username_or_email = data.get('username_or_email', '').strip()
    password = data.get('password', '')

    if not username_or_email or not password:
        return jsonify({"success": False, "message": "Username/email and password are required."}), 400

    result = auth_service.authenticate_user(username_or_email, password)
    if not result["success"]:
        return jsonify(result), 401

    # Store token in session for session management if needed
    session['auth_token'] = result['token']
    session['user_id'] = result['user_id']

    return jsonify(result), 200


@auth_bp.route('/logout', methods=['POST'])
def logout_route():
    auth_service.logout_user()
    return jsonify({"success": True, "message": "Logged out successfully."}), 200


@auth_bp.route('/change-password', methods=['POST'])
def change_password_route():
    if 'user_id' not in session:
        return jsonify({"success": False, "message": "Authentication required."}), 401

    data = request.get_json() or {}
    current_password = data.get('current_password', '')
    new_password = data.get('new_password', '')

    if not current_password or not new_password:
        return jsonify({"success": False, "message": "Current and new passwords are required."}), 400

    user_id = session['user_id']
    result = auth_service.change_password(user_id, current_password, new_password)
    status_code = 200 if result["success"] else 400
    return jsonify(result), status_code


@auth_bp.route('/password-reset/initiate', methods=['POST'])
def initiate_password_reset_route():
    data = request.get_json() or {}
    email = data.get('email', '').strip().lower()

    if not email:
        return jsonify({"success": False, "message": "Email is required."}), 400

    result = auth_service.initiate_password_reset(email)
    # Always return 200 to avoid email enumeration
    return jsonify(result), 200


@auth_bp.route('/password-reset/complete', methods=['POST'])
def complete_password_reset_route():
    data = request.get_json() or {}
    reset_token = data.get('reset_token', '')
    new_password = data.get('new_password', '')

    if not reset_token or not new_password:
        return jsonify({"success": False, "message": "Reset token and new password are required."}), 400

    result = auth_service.reset_password(reset_token, new_password)
    status_code = 200 if result["success"] else 400
    return jsonify(result), status_code


@auth_bp.before_app_request
def verify_auth_token():
    # This hook can be used to verify token on protected routes if needed
    # Example: check Authorization header or session token
    pass
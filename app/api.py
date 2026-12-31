"""FastAPI backend and responsive browser-based chat for the CA Agent."""

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import HumanMessage, ToolMessage
from pydantic import BaseModel, Field
from starlette.middleware.httpsredirect import HTTPSRedirectMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from html import escape as html_escape
import io
import os
import re
import secrets
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from app.graph import build_graph
from app import auth, document_service, registration, storage
from app.auth import PlatformAdmin, Staff
from app.client_config import configured_firm_id
from app.schemas import AgentResponse
from app.tracing import create_langfuse_callback, flush_langfuse

# =============================================================================
# APPLICATION SETUP
# =============================================================================

load_dotenv()

app = FastAPI(
    title="CA Document Collection Agent",
    description="Web Chat interface for the CA Firm ITR/GST Agent.",
    version="1.0.0",
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOW_ORIGINS", "").split(",")
    if origin.strip()
]
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

if os.getenv("FORCE_HTTPS_REDIRECT", "").strip().lower() == "true":
    app.add_middleware(HTTPSRedirectMiddleware)

trusted_hosts = [
    host.strip()
    for host in os.getenv("TRUSTED_HOSTS", "").split(",")
    if host.strip()
]
if trusted_hosts:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=trusted_hosts,
    )


@app.exception_handler(auth.AuthError)
async def auth_error_handler(request: Request, exc: auth.AuthError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": str(exc)},
    )

graph = build_graph()
langfuse_handler, langfuse_client = create_langfuse_callback()


def get_trace_config(thread_id: str, firm_id: str):
    """Build graph configuration with optional Langfuse tracing."""
    config = {
        "configurable": {
            "thread_id": f"{firm_id}:{thread_id}",
            "firm_id": firm_id,
        }

    }

    if langfuse_handler:
        config["callbacks"] = [langfuse_handler]

    return config


# =============================================================================
# REQUEST MODELS
# =============================================================================

class ChatIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=4000)


class ApproveIn(BaseModel):
    thread_id: str = Field(min_length=1, max_length=100)
    approve: bool


class LoginIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)
    remember: bool = False


class RegistrationIn(BaseModel):
    ca_name: str = Field(min_length=1, max_length=150)
    email: str = Field(min_length=3, max_length=254)
    phone: str = Field(min_length=7, max_length=30)
    firm_name: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    state: str = Field(min_length=1, max_length=100)
    registration_number: str = Field(min_length=1, max_length=100)
    website: str = Field(default="", max_length=300)


class RejectRegistrationIn(BaseModel):
    reason: str = Field(default="", max_length=1000)


# =============================================================================
# RESPONSE HELPERS
# =============================================================================

def content_to_text(content) -> str:
    """Convert supported LLM response formats into plain text."""
    if isinstance(content, str):
        return content.strip()

    if isinstance(content, list):
        text_parts = []

        for block in content:
            if isinstance(block, str):
                text_parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    text_parts.append(text)

        return "\n".join(text_parts).strip()

    if content is None:
        return ""

    return str(content).strip()


def format_response(reply: str, pending_action=None):
    """Return a consistent structured response."""
    reply = content_to_text(reply)

    if pending_action and not reply:
        reply = (
            "This action is ready for review. "
            "Please approve or reject it before it proceeds."
        )
    elif not reply:
        reply = "I couldn't generate a response. Please try asking again."

    response = AgentResponse(
        status="pending" if pending_action else "success",
        message=reply,
        data=pending_action,
        requires_approval=pending_action is not None,
    )

    return {
        **response.model_dump(),
        "reply": reply,
        "pending_action": pending_action,
    }


# =============================================================================
# AUTHENTICATION AND WEB CHAT INTERFACE
# =============================================================================

def _secure_cookie(request: Request) -> bool:
    return (
        os.getenv("ENVIRONMENT", "development").strip().lower() == "production"
        or os.getenv("RENDER", "").strip().lower() == "true"
        or request.url.scheme == "https"
    )


def _clear_auth_cookies(response: Response) -> None:
    for name in ("ca_access", "ca_refresh", "ca_remember", "ca_csrf"):
        response.delete_cookie(name, path="/")


def _clear_platform_admin_cookies(response: Response) -> None:
    for name in ("pa_access", "pa_refresh", "pa_csrf"):
        response.delete_cookie(name, path="/")


def _set_session_cookies(
    response: Response,
    request: Request,
    session: auth.AuthSession,
    remember: bool,
) -> None:
    secure = _secure_cookie(request)
    response.set_cookie(
        "ca_access",
        session.access_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
        max_age=session.expires_in,
    )
    response.set_cookie(
        "ca_refresh",
        session.refresh_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
        max_age=2592000 if remember else None,
    )
    response.set_cookie(
        "ca_remember",
        "1" if remember else "0",
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
        max_age=2592000 if remember else None,
    )


async def get_current_staff(
    request: Request,
    response: Response,
) -> Staff:
    """Verify the browser session and trusted active membership."""

    access_token = request.cookies.get("ca_access")
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        access_token = authorization[7:].strip()

    refresh_token = request.cookies.get("ca_refresh")
    remember = request.cookies.get("ca_remember") == "1"

    if not access_token:
        raise auth.AuthError("Authentication required.", 401)

    try:
        user = auth.get_user(access_token)
    except auth.AuthError as exc:
        if exc.status_code != 401 or not refresh_token:
            _clear_auth_cookies(response)
            raise
        try:
            session = auth.refresh_session(refresh_token)
            _set_session_cookies(response, request, session, remember)
            user = auth.get_user(session.access_token)
            access_token = session.access_token
        except auth.AuthError:
            _clear_auth_cookies(response)
            raise auth.AuthError("Session expired. Please sign in again.", 401)

    staff = auth.get_staff(user["id"])
    if staff.status != "active":
        raise auth.AuthError("This CA staff account is inactive.", 403)
    return staff


async def get_current_platform_admin(
    request: Request,
    response: Response,
) -> PlatformAdmin:
    access_token = request.cookies.get("pa_access")
    refresh_token = request.cookies.get("pa_refresh")
    if not access_token:
        raise auth.AuthError("Platform administrator authentication required.", 401)
    try:
        user = auth.get_user(access_token)
    except auth.AuthError as exc:
        if exc.status_code != 401 or not refresh_token:
            _clear_platform_admin_cookies(response)
            raise
        try:
            session = auth.refresh_session(refresh_token)
            response.set_cookie(
                "pa_access",
                session.access_token,
                httponly=True,
                secure=_secure_cookie(request),
                samesite="lax",
                path="/",
                max_age=session.expires_in,
            )
            response.set_cookie(
                "pa_refresh",
                session.refresh_token,
                httponly=True,
                secure=_secure_cookie(request),
                samesite="lax",
                path="/",
                max_age=2592000,
            )
            user = auth.get_user(session.access_token)
        except auth.AuthError:
            _clear_platform_admin_cookies(response)
            raise auth.AuthError("Administrator session expired.", 401)
    return auth.get_platform_admin(user["id"])


def require_csrf(request: Request) -> None:
    """Validate the CSRF double-submit token for cookie-auth requests."""

    cookie_token = request.cookies.get("ca_csrf")
    header_token = request.headers.get("X-CSRF-Token")
    if not cookie_token or not header_token or not secrets.compare_digest(
        cookie_token,
        header_token,
    ):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")


def require_platform_admin_csrf(request: Request) -> None:
    cookie_token = request.cookies.get("pa_csrf")
    header_token = request.headers.get("X-CSRF-Token")
    if not cookie_token or not header_token or not secrets.compare_digest(
        cookie_token,
        header_token,
    ):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")


LOGIN_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CA Desk | Sign In</title>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@700;800&display=swap" rel="stylesheet">
  <style>
    :root{--green:#0b3328;--green2:#146c50;--mint:#edf8f1;--ink:#1a2620;--muted:#68766e;--border:#dce5df}
    *{box-sizing:border-box} body{margin:0;min-height:100vh;display:grid;place-items:center;background:linear-gradient(135deg,#f7faf8,#edf8f1);font-family:"DM Sans",sans-serif;color:var(--ink)}
    .login{width:min(420px,calc(100vw - 32px));padding:30px;border:1px solid var(--border);border-radius:14px;background:#fff;box-shadow:0 18px 50px rgba(11,51,40,.12)}
    .brand{display:flex;align-items:center;gap:12px;margin-bottom:24px}.logo{width:44px;height:44px;border-radius:9px;background:var(--green);color:#fff;display:grid;place-items:center;font-family:Manrope,sans-serif;font-weight:800}.title{font-family:Manrope,sans-serif;font-size:20px;font-weight:800}.subtitle{font-size:12px;color:var(--muted)}
    h1{font-family:Manrope,sans-serif;font-size:22px;margin:0 0 6px}.intro{font-size:13px;color:var(--muted);margin:0 0 22px}
    label{display:grid;gap:6px;font-size:12px;font-weight:700;margin-top:14px}.field{height:42px;padding:0 12px;border:1px solid var(--border);border-radius:7px;font:inherit}.password-wrap{position:relative}.password-wrap .field{width:100%;padding-right:45px}.show-password{position:absolute;right:8px;top:8px;border:0;background:transparent;color:var(--green2);font-size:12px;font-weight:700;cursor:pointer}
    .remember{display:flex;align-items:center;gap:8px;margin-top:16px;font-size:12px;color:var(--muted)}.remember input{accent-color:var(--green2)}
    .submit{width:100%;height:42px;margin-top:18px;border:0;border-radius:7px;background:var(--green);color:#fff;font-weight:700;cursor:pointer}.submit:disabled{opacity:.65;cursor:wait}
    .error{min-height:18px;margin-top:12px;color:#991b1b;font-size:12px}.note{margin-top:18px;padding-top:14px;border-top:1px solid var(--border);font-size:11px;color:var(--muted)}
    .register-link{display:block;margin-top:16px;text-align:center;color:var(--green2);font-size:13px;font-weight:700;text-decoration:none}
  </style>
</head>
<body>
  <main class="login">
    <div class="brand"><div class="logo">CA</div><div><div class="title">CA Desk</div><div class="subtitle">CA Firm Assistant</div></div></div>
    <h1>CA staff sign in</h1>
    <p class="intro">Sign in with your authorised CA Desk account.</p>
    <form id="loginForm">
      <label>Email address<input class="field" id="email" type="email" autocomplete="email" required></label>
      <label>Password<div class="password-wrap"><input class="field" id="password" type="password" autocomplete="current-password" required><button class="show-password" id="showPassword" type="button">Show</button></div></label>
      <label class="remember"><input id="remember" type="checkbox">Remember me on this device</label>
      <button class="submit" id="submit" type="submit">Sign In</button>
      <div class="error" id="error" role="alert" aria-live="polite"></div>
    </form>
    <div class="note">CA accounts are created or invited by an authorised administrator. Public self-registration is not available.</div>
    <a class="register-link" href="/register">New to CA Desk? Register Your Firm</a>
  </main>
  <script>
    const form=document.getElementById("loginForm"),submit=document.getElementById("submit"),error=document.getElementById("error"),password=document.getElementById("password");
    document.getElementById("showPassword").addEventListener("click",()=>{const show=password.type==="password";password.type=show?"text":"password";document.getElementById("showPassword").textContent=show?"Hide":"Show"});
    form.addEventListener("submit",async event=>{event.preventDefault();submit.disabled=true;submit.textContent="Signing in...";error.textContent="";
      try{const response=await fetch("/api/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:document.getElementById("email").value.trim(),password:password.value,remember:document.getElementById("remember").checked})});const data=await response.json();if(!response.ok)throw new Error(data.detail||"Sign-in failed.");window.location.reload();}
      catch(exc){error.textContent=exc.message;}finally{submit.disabled=false;submit.textContent="Sign In";}
    });

  </script>
</body>
</html>"""


REGISTER_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CA Desk | Register Your Firm</title>
<link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@700;800&display=swap" rel="stylesheet">
<style>
:root{--green:#0b3328;--green2:#146c50;--mint:#edf8f1;--ink:#1a2620;--muted:#68766e;--border:#dce5df}*{box-sizing:border-box}body{margin:0;min-height:100vh;background:linear-gradient(135deg,#f7faf8,#edf8f1);font-family:"DM Sans",sans-serif;color:var(--ink)}.page{width:min(760px,calc(100vw - 32px));margin:36px auto;padding:28px;border:1px solid var(--border);border-radius:14px;background:#fff;box-shadow:0 18px 50px rgba(11,51,40,.12)}.brand{display:flex;align-items:center;gap:12px}.logo{width:44px;height:44px;border-radius:9px;background:var(--green);color:#fff;display:grid;place-items:center;font-family:Manrope,sans-serif;font-weight:800}.title{font-family:Manrope,sans-serif;font-size:20px;font-weight:800}.back{display:inline-block;margin:20px 0;color:var(--green2);font-weight:700;text-decoration:none}h1{font-family:Manrope,sans-serif;margin:0 0 6px}.intro{color:var(--muted);font-size:13px;margin-bottom:22px}.section{margin-top:22px;padding-top:18px;border-top:1px solid var(--border)}.section h2{font-family:Manrope,sans-serif;font-size:15px;margin:0 0 12px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}label{display:grid;gap:6px;font-size:12px;font-weight:700}input{height:42px;padding:0 12px;border:1px solid var(--border);border-radius:7px;font:inherit}.submit{width:100%;height:43px;margin-top:22px;border:0;border-radius:7px;background:var(--green);color:#fff;font-weight:700;cursor:pointer}.submit:disabled{opacity:.65}.status{min-height:22px;margin-top:12px;color:var(--green2);font-size:13px}.status.error{color:#991b1b}.note{font-size:11px;color:var(--muted)}@media(max-width:600px){.page{margin:16px auto;padding:20px}.grid{grid-template-columns:1fr}}
</style>
</head>
<body><main class="page">
<div class="brand"><div class="logo">CA</div><div><div class="title">CA Desk</div><div class="subtitle">CA Firm Assistant</div></div></div>
<a class="back" href="/"><span class="back-arrow" aria-hidden="true">&larr;</span><span>Back to Sign In</span></a>
<h1>Register Your Firm</h1><p class="intro">Submit your CA firm details for platform administrator review. Registration requires approval before account credentials are issued.</p>
<form id="registrationForm">
<div class="section"><h2>CA Details</h2><div class="grid">
<label>CA full name<input name="ca_name" required maxlength="150"></label>
<label>Professional email<input name="email" type="email" required maxlength="254"></label>
<label>Phone number<input name="phone" type="tel" required maxlength="30"></label>
</div></div>
<div class="section"><h2>Firm Details</h2><div class="grid">
<label>CA firm name<input name="firm_name" required maxlength="200"></label>
<label>City<input name="city" required maxlength="100"></label>
<label>State<input name="state" required maxlength="100"></label>
<label>Firm registration number<input name="registration_number" required maxlength="100"></label>
<label>Firm website (optional)<input name="website" type="url" maxlength="300" placeholder="https://"></label>
</div></div>
<div class="section"><h2>Account Details</h2><p class="note">Password credentials are not collected here. After approval, Supabase will send a secure invitation for password setup.</p></div>
<button class="submit" id="submit" type="submit">Submit Registration Request</button>
<div class="status" id="status" role="status" aria-live="polite"></div>
</form>
</main>
<script>
const form=document.getElementById("registrationForm"),submit=document.getElementById("submit"),status=document.getElementById("status");
form.addEventListener("submit",async event=>{event.preventDefault();submit.disabled=true;submit.textContent="Submitting...";status.className="status";status.textContent="";
const data=Object.fromEntries(new FormData(form).entries());try{const response=await fetch("/api/registration-requests",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});const result=await response.json();if(!response.ok)throw new Error(result.detail||"Registration request failed.");status.textContent=result.message;form.reset();}catch(error){status.className="status error";status.textContent=error.message;}finally{submit.disabled=false;submit.textContent="Submit Registration Request";}
});
</script>
</body></html>"""


STAFF_LOGIN_DESIGN = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CA Desk | CA Staff Sign In</title>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@700;800&display=swap" rel="stylesheet">
  <style>
    :root{--green:#064E3B;--teal:#008C7A;--mint:#F2FAF7;--ink:#172B26;--muted:#64746E;--border:#DCEBE5}
    *{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;overflow:hidden;background:var(--mint);font-family:"DM Sans",Arial,sans-serif;color:var(--ink)}
    body::before,body::after{content:"";position:fixed;width:78vw;height:38vw;border-radius:50%;background:#DFF3EA;opacity:.72;z-index:-1}
    body::before{left:-24vw;bottom:-24vw}body::after{right:-26vw;top:-25vw;background:#E7F7F1}
    .shape{position:fixed;inset:auto -10vw -20vw auto;width:60vw;height:35vw;border:1px solid #B8DED2;border-radius:50%;transform:rotate(-12deg);z-index:-1}
    .card{width:min(590px,calc(100vw - 32px));padding:34px 42px 38px;border:1px solid var(--border);border-top:4px solid var(--teal);border-radius:16px;background:#fff;box-shadow:0 22px 55px rgba(6,78,59,.14)}
    .brand{display:flex;justify-content:center;margin-bottom:18px}.brand-logo{width:240px;height:auto;display:block;object-fit:contain}
    h1{font-family:Manrope,sans-serif;font-size:30px;line-height:1.2;text-align:center;margin:0}.subtitle{text-align:center;color:var(--muted);font-size:14px;margin:8px 0 26px}
    label{display:grid;gap:7px;font-size:12px;font-weight:700;margin-top:15px}.field-wrap{position:relative}.field-icon{position:absolute;left:13px;top:50%;transform:translateY(-50%);width:18px;height:18px;stroke:#64746E;fill:none;stroke-width:1.8}.field{width:100%;height:48px;padding:0 44px;border:1px solid #CADDD5;border-radius:8px;background:#fff;font:inherit;color:var(--ink);outline:none}.field:focus{border-color:var(--teal);box-shadow:0 0 0 3px rgba(0,140,122,.10)}
    .toggle{position:absolute;right:10px;top:50%;transform:translateY(-50%);border:0;background:transparent;color:#64746E;cursor:pointer;padding:6px}.toggle svg{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.8}
    .remember{display:flex;align-items:center;gap:8px;margin-top:16px;font-size:12px;color:var(--muted)}.remember input{accent-color:var(--teal)}
    .submit{width:100%;height:48px;margin-top:22px;border:0;border-radius:8px;background:var(--green);color:#fff;font-family:Manrope,sans-serif;font-size:14px;font-weight:800;cursor:pointer;box-shadow:0 8px 18px rgba(6,78,59,.18)}.submit:disabled{opacity:.65;cursor:wait}
    .error{min-height:20px;margin-top:12px;color:#DC2626;font-size:12px;text-align:center}.register-link{display:block;margin-top:14px;text-align:center;color:var(--teal);font-size:13px;font-weight:700;text-decoration:none}
    @media(max-width:600px){body{overflow:auto;padding:20px 0}.card{padding:26px 22px;width:calc(100vw - 24px)}h1{font-size:24px}.brand-logo{width:210px}}
  </style>
</head>
<body><div class="shape"></div><main class="card">
  <div class="brand"><img class="brand-logo" src="/static/ca-desk-logo-login.png" alt="CA Desk - CA Firm Assistant"></div>
  <h1>CA Staff Sign In</h1><p class="subtitle">Sign in with your authorised CA Desk account.</p>
  <form id="loginForm">
    <label>Email address<div class="field-wrap"><svg class="field-icon" viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/></svg><input class="field" id="email" type="email" autocomplete="email" required></div></label>
    <label>Password<div class="field-wrap"><svg class="field-icon" viewBox="0 0 24 24"><rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></svg><input class="field" id="password" type="password" autocomplete="current-password" required><button class="toggle" id="showPassword" type="button" aria-label="Show password"><svg viewBox="0 0 24 24"><path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg></button></div></label>
    <label class="remember"><input id="remember" type="checkbox">Remember me on this device</label>
    <button class="submit" id="submit" type="submit">Sign In</button><div class="error" id="error" role="alert" aria-live="polite"></div>
  </form>
  <a class="register-link" href="/register">New to CA Desk? Register Your Firm</a>
</main>
<script>
const form=document.getElementById("loginForm"),submit=document.getElementById("submit"),error=document.getElementById("error"),password=document.getElementById("password");
document.getElementById("showPassword").addEventListener("click",()=>{const show=password.type==="password";password.type=show?"text":"password";document.getElementById("showPassword").setAttribute("aria-label",show?"Hide password":"Show password");});
form.addEventListener("submit",async event=>{event.preventDefault();submit.disabled=true;submit.textContent="Signing in...";error.textContent="";
try{const response=await fetch("/api/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:document.getElementById("email").value.trim(),password:password.value,remember:document.getElementById("remember").checked})});const data=await response.json();if(!response.ok)throw new Error(data.detail||"Sign-in failed.");window.location.reload();}
catch(exc){error.textContent=exc.message;}finally{submit.disabled=false;submit.textContent="Sign In";}
});
</script>
</body></html>"""


STAFF_REGISTER_DESIGN = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CA Desk | Register Your Firm</title>
<link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@700;800&display=swap" rel="stylesheet">
<style>
:root{--green:#064E3B;--teal:#008C7A;--mint:#F2FAF7;--ink:#172B26;--muted:#64746E;--border:#DCEBE5}
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:var(--mint);font-family:"DM Sans",Arial,sans-serif;color:var(--ink)}
body::before,body::after{content:"";position:fixed;width:78vw;height:38vw;border-radius:50%;background:#DFF3EA;opacity:.72;z-index:-1}body::before{left:-24vw;bottom:-24vw}body::after{right:-26vw;top:-25vw;background:#E7F7F1}
.page{width:min(760px,calc(100vw - 32px));margin:36px auto;padding:28px;border:1px solid var(--border);border-top:4px solid var(--teal);border-radius:16px;background:#fff;box-shadow:0 18px 50px rgba(6,78,59,.12)}.brand{display:flex;justify-content:center;margin-bottom:10px}.brand-logo{width:240px;height:auto;display:block;object-fit:contain}.back{display:inline-flex;align-items:center;gap:7px;margin:10px 0 18px;padding:8px 13px;border:1px solid #C8E5D7;border-radius:8px;background:#E8F5EF;color:#064E3B;font-size:13px;font-weight:600;text-decoration:none;transition:background-color .15s ease,border-color .15s ease,color .15s ease}.back:hover{background:#D8EEE4;border-color:#A8D5C2;color:#064E3B}.back:focus-visible{outline:2px solid #008C7A;outline-offset:2px}.back-arrow{font-size:18px;line-height:1}h1{font-family:Manrope,sans-serif;font-size:27px;text-align:center;margin:0 0 6px}.intro{text-align:center;color:var(--muted);font-size:13px;margin:0 0 22px}.section{margin-top:22px;padding-top:18px;border-top:1px solid var(--border)}.section h2{font-family:Manrope,sans-serif;font-size:15px;margin:0 0 12px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}label{display:grid;gap:6px;font-size:12px;font-weight:700}input{height:42px;padding:0 12px;border:1px solid #CADDD5;border-radius:8px;font:inherit;outline:none}input:focus{border-color:var(--teal);box-shadow:0 0 0 3px rgba(0,140,122,.10)}.submit{width:100%;height:43px;margin-top:22px;border:0;border-radius:8px;background:var(--green);color:#fff;font-weight:700;cursor:pointer}.submit:disabled{opacity:.65}.status{min-height:22px;margin-top:12px;color:#15803D;font-size:13px}.status.error{color:#DC2626}.note{font-size:11px;color:var(--muted)}
@media(max-width:600px){.page{margin:16px auto;padding:20px;width:calc(100vw - 24px)}.grid{grid-template-columns:1fr}.brand-logo{width:210px}h1{font-size:23px}}
</style>
</head>
<body><main class="page">
<div class="brand"><img class="brand-logo" src="/static/ca-desk-logo-login.png" alt="CA Desk - CA Firm Assistant"></div>
<a class="back" href="/"><span class="back-arrow" aria-hidden="true">&larr;</span><span>Back to Sign In</span></a>
<h1>Register Your Firm</h1><p class="intro">Submit your CA firm details for platform administrator review. Registration requires approval before account credentials are issued.</p>
<form id="registrationForm">
<div class="section"><h2>CA Details</h2><div class="grid">
<label>CA full name<input name="ca_name" required maxlength="150"></label>
<label>Professional email<input name="email" type="email" required maxlength="254"></label>
<label>Phone number<input name="phone" type="tel" required maxlength="30"></label>
</div></div>
<div class="section"><h2>Firm Details</h2><div class="grid">
<label>CA firm name<input name="firm_name" required maxlength="200"></label>
<label>City<input name="city" required maxlength="100"></label>
<label>State<input name="state" required maxlength="100"></label>
<label>Firm registration number<input name="registration_number" required maxlength="100"></label>
<label>Firm website (optional)<input name="website" type="url" maxlength="300" placeholder="https://"></label>
</div></div>
<div class="section"><h2>Account Details</h2><p class="note">Password credentials are not collected here. After approval, Supabase will send a secure invitation for password setup.</p></div>
<button class="submit" id="submit" type="submit">Submit Registration Request</button><div class="status" id="status" role="status" aria-live="polite"></div>
</form>
</main>
<script>
const form=document.getElementById("registrationForm"),submit=document.getElementById("submit"),status=document.getElementById("status");
form.addEventListener("submit",async event=>{event.preventDefault();submit.disabled=true;submit.textContent="Submitting...";status.className="status";status.textContent="";
const data=Object.fromEntries(new FormData(form).entries());try{const response=await fetch("/api/registration-requests",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});const result=await response.json();if(!response.ok)throw new Error(result.detail||"Registration request failed.");status.textContent=result.message;form.reset();}catch(error){status.className="status error";status.textContent=error.message;}finally{submit.disabled=false;submit.textContent="Submit Registration Request";}
});
</script>
</body></html>"""


ADMIN_LOGIN_HTML = r"""<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CA Desk | Platform Admin</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#edf8f1;font-family:Arial,sans-serif;color:#1a2620}.card{width:min(390px,calc(100vw - 32px));padding:28px;border-radius:12px;background:#fff;border:1px solid #dce5df}h1{font-size:22px}.field{display:grid;gap:6px;margin-top:14px;font-weight:bold;font-size:12px}input{height:42px;padding:0 12px;border:1px solid #dce5df;border-radius:7px}.submit{width:100%;height:42px;margin-top:18px;border:0;border-radius:7px;background:#0b3328;color:#fff;font-weight:bold}.error{min-height:20px;color:#991b1b;font-size:12px}</style></head><body><main class="card"><h1>Platform Administrator</h1><p>Authorised platform administrator sign in.</p><form id="form"><label class="field">Email<input id="email" type="email" required></label><label class="field">Password<input id="password" type="password" required></label><button class="submit" id="submit">Sign In</button><div class="error" id="error"></div></form></main><script>const form=document.getElementById("form"),submit=document.getElementById("submit"),error=document.getElementById("error");form.addEventListener("submit",async e=>{e.preventDefault();submit.disabled=true;error.textContent="";try{const r=await fetch("/api/platform-admin/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:email.value.trim(),password:password.value})});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Sign-in failed.");location.reload();}catch(x){error.textContent=x.message;}finally{submit.disabled=false}});</script></body></html>"""


ADMIN_HTML = r"""<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CA Desk | Platform Administration</title><style>:root{--green:#0b3328;--mint:#edf8f1;--border:#dce5df}*{box-sizing:border-box}body{margin:0;background:#f7f9f8;font-family:Arial,sans-serif;color:#1a2620}.top{height:68px;padding:0 24px;background:#fff;border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between}.brand{font-weight:bold;color:var(--green)}main{max-width:1180px;margin:24px auto;padding:0 16px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}.stat,.panel{border:1px solid var(--border);border-radius:10px;background:#fff;padding:16px}.stat strong{display:block;font-size:24px;color:var(--green)}.panel{margin-top:16px;overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:12px}th,td{padding:9px;border-bottom:1px solid #eaeeeb;text-align:left;white-space:nowrap}th{background:#f0f4f2}.action{border:1px solid #b9d8c6;border-radius:5px;background:var(--mint);color:var(--green);padding:5px 8px;font-weight:bold;cursor:pointer}.details{margin-top:14px;padding:14px;border:1px solid var(--border);border-radius:8px;background:#f8faf9}.error{color:#991b1b}.logout{border:0;background:transparent;color:var(--green);font-weight:bold;cursor:pointer}@media(max-width:700px){.stats{grid-template-columns:1fr 1fr}.top{padding:0 12px}}</style></head><body><header class="top"><div class="brand">CA Desk · Platform Administration</div><button class="logout" id="logout">Logout</button></header><main><div class="stats"><div class="stat">Total<strong id="total">0</strong></div><div class="stat">Pending<strong id="pending">0</strong></div><div class="stat">Approved<strong id="approved">0</strong></div><div class="stat">Rejected<strong id="rejected">0</strong></div></div><section class="panel"><h2>Firm Registration Requests</h2><div id="status"></div><div style="overflow-x:auto"><table><thead><tr><th>CA name</th><th>Firm name</th><th>Email</th><th>Phone</th><th>City</th><th>Registration number</th><th>Submitted</th><th>Status</th><th>Action</th></tr></thead><tbody id="rows"></tbody></table></div><div class="details" id="details" hidden></div></section></main><script>
const csrf=()=>{const c=document.cookie.split("; ").find(x=>x.startsWith("pa_csrf="));return c?decodeURIComponent(c.split("=")[1]):""};const status=document.getElementById("status"),rows=document.getElementById("rows"),details=document.getElementById("details");let requests=[];
async function load(){status.textContent="Loading...";try{const r=await fetch("/api/admin/registration-requests");const d=await r.json();if(!r.ok)throw new Error(d.detail||"Unable to load.");requests=d.requests||[];total.textContent=requests.length;pending.textContent=requests.filter(x=>x.status==="pending").length;approved.textContent=requests.filter(x=>x.status==="approved").length;rejected.textContent=requests.filter(x=>x.status==="rejected").length;rows.textContent="";requests.forEach(x=>{const tr=document.createElement("tr");tr.innerHTML=`<td>${x.ca_name||""}</td><td>${x.firm_name||""}</td><td>${x.email||""}</td><td>${x.phone||""}</td><td>${x.city||""}</td><td>${x.registration_number||""}</td><td>${x.submitted_at?new Date(x.submitted_at).toLocaleString():""}</td><td>${x.status||""}</td><td></td>`;const td=tr.lastElementChild;const view=document.createElement("button");view.className="action";view.textContent="View Details";view.onclick=()=>{details.hidden=false;details.innerHTML=`<b>${x.ca_name||""}</b><br>Firm: ${x.firm_name||""}<br>Email: ${x.email||""}<br>Phone: ${x.phone||""}<br>City/State: ${x.city||""}, ${x.state||""}<br>Registration: ${x.registration_number||""}<br>Website: ${x.website||"—"}<br>Status: ${x.status||""}<br><br>`;if(x.status==="pending"){const approve=document.createElement("button");approve.className="action";approve.textContent="Approve";approve.onclick=()=>approveRequest(x.id);const reject=document.createElement("button");reject.className="action";reject.textContent="Reject";reject.onclick=()=>rejectRequest(x.id);details.append(approve,document.createTextNode(" "),reject);} };td.append(view);rows.append(tr)});status.textContent="";}catch(e){status.className="error";status.textContent=e.message}}
async function approveRequest(id){if(!confirm("Approve and provision this firm?"))return;status.textContent="Provisioning...";try{const r=await fetch(`/api/admin/registration-requests/${id}/approve`,{method:"POST",headers:{"X-CSRF-Token":csrf()}});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Approval failed.");status.textContent="Request approved and provisioned.";load();}catch(e){status.className="error";status.textContent=e.message}}
async function rejectRequest(id){const reason=prompt("Optional rejection reason:")||"";status.textContent="Rejecting...";try{const r=await fetch(`/api/admin/registration-requests/${id}/reject`,{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf()},body:JSON.stringify({reason})});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Rejection failed.");status.textContent="Request rejected.";load();}catch(e){status.className="error";status.textContent=e.message}}
document.getElementById("logout").onclick=async()=>{await fetch("/api/platform-admin/logout",{method:"POST",headers:{"X-CSRF-Token":csrf()}});location.reload()};
load();
</script></body></html>"""


ADMIN_LOGIN_DESIGN = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CA Desk | Platform Administrator</title>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@700;800&display=swap" rel="stylesheet">
  <style>
    :root{--green:#0b3328;--teal:#0f7a68;--mint:#edf8f1;--ink:#1a2620;--muted:#68766e;--border:#dce5df}
    *{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;overflow:hidden;background:#f4fbf8;font-family:"DM Sans",Arial,sans-serif;color:var(--ink)}
    body::before,body::after{content:"";position:fixed;width:75vw;height:42vw;border-radius:50%;background:#dff3e9;opacity:.72;z-index:-1}
    body::before{left:-22vw;bottom:-25vw}body::after{right:-22vw;top:-28vw;background:#e8f7f1}
    .shape{position:fixed;inset:auto -12vw -18vw auto;width:54vw;height:30vw;border:1px solid #b8dfd0;border-radius:50%;transform:rotate(-12deg);z-index:-1}
    .card{width:min(590px,calc(100vw - 32px));padding:34px 42px 38px;border:1px solid #dce9e3;border-top:4px solid var(--teal);border-radius:16px;background:#fff;box-shadow:0 22px 55px rgba(11,51,40,.14)}
    .brand{display:flex;flex-direction:column;align-items:center;gap:10px;margin-bottom:18px}.brand-logo{width:240px;height:auto;display:block;object-fit:contain}
    h1{font-family:Manrope,sans-serif;font-size:30px;line-height:1.2;text-align:center;margin:0}.subtitle{text-align:center;color:var(--muted);font-size:14px;margin:8px 0 26px}
    label{display:grid;gap:7px;font-size:12px;font-weight:700;margin-top:15px}.field-wrap{position:relative}.field-icon{position:absolute;left:13px;top:50%;transform:translateY(-50%);width:18px;height:18px;stroke:#68766e;fill:none;stroke-width:1.8}.field{width:100%;height:48px;padding:0 44px;border:1px solid #cbdad2;border-radius:8px;background:#fff;font:inherit;color:var(--ink);outline:none}.field:focus{border-color:var(--teal);box-shadow:0 0 0 3px rgba(15,122,104,.10)}
    .toggle{position:absolute;right:10px;top:50%;transform:translateY(-50%);border:0;background:transparent;color:#68766e;cursor:pointer;padding:6px}.toggle svg{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.8}
    .submit{width:100%;height:48px;margin-top:24px;border:0;border-radius:8px;background:var(--teal);color:#fff;font-family:Manrope,sans-serif;font-size:14px;font-weight:800;cursor:pointer;box-shadow:0 8px 18px rgba(15,122,104,.18)}.submit:disabled{opacity:.65;cursor:wait}
    .error{min-height:20px;margin-top:12px;color:#991b1b;font-size:12px;text-align:center}
    @media(max-width:600px){body{overflow:auto;padding:20px 0}.card{padding:26px 22px;width:calc(100vw - 24px)}h1{font-size:24px}.logo{width:70px;height:70px;font-size:27px}}
  </style>
</head>
<body>
  <div class="shape"></div>
  <main class="card">
    <div class="brand"><img class="brand-logo" src="/static/ca-desk-logo-login.png" alt="CA Desk - CA Firm Assistant"></div>
    <h1>Platform Administrator</h1>
    <p class="subtitle">Authorised platform administrator sign in.</p>
    <form id="form">
      <label>Email
        <div class="field-wrap">
          <svg class="field-icon" viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/></svg>
          <input class="field" id="email" type="email" autocomplete="email" required>
        </div>
      </label>
      <label>Password
        <div class="field-wrap">
          <svg class="field-icon" viewBox="0 0 24 24"><rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></svg>
          <input class="field" id="password" type="password" autocomplete="current-password" required>
          <button class="toggle" id="togglePassword" type="button" aria-label="Show password">
            <svg viewBox="0 0 24 24"><path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>
          </button>
        </div>
      </label>
      <button class="submit" id="submit" type="submit">Sign In</button>
      <div class="error" id="error" role="alert" aria-live="polite"></div>
    </form>
  </main>
  <script>
    const form=document.getElementById("form"),submit=document.getElementById("submit"),error=document.getElementById("error"),password=document.getElementById("password");
    document.getElementById("togglePassword").addEventListener("click",()=>{const show=password.type==="password";password.type=show?"text":"password";document.getElementById("togglePassword").setAttribute("aria-label",show?"Hide password":"Show password");});
    form.addEventListener("submit",async e=>{e.preventDefault();submit.disabled=true;submit.textContent="Signing in...";error.textContent="";
      try{const r=await fetch("/api/platform-admin/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({email:document.getElementById("email").value.trim(),password:password.value})});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Sign-in failed.");location.reload();}
      catch(x){error.textContent=x.message;}finally{submit.disabled=false;submit.textContent="Sign In";}
    });
  </script>
</body>
</html>"""


ADMIN_DASHBOARD_DESIGN = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CA Desk | Platform Administration</title>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@700;800&display=swap" rel="stylesheet">
  <style>
    :root{--green:#0b3328;--teal:#0f7a68;--mint:#edf8f1;--ink:#1a2620;--muted:#68766e;--border:#dce5df}
    *{box-sizing:border-box}body{margin:0;background:#f5faf8;font-family:"DM Sans",Arial,sans-serif;color:var(--ink)}.top{height:76px;padding:0 clamp(16px,3vw,42px);background:#fff;border-bottom:1px solid #dce8e2;display:flex;align-items:center;justify-content:space-between;box-shadow:0 2px 12px rgba(11,51,40,.04)}.brand{display:flex;align-items:center;gap:14px;min-width:0}.admin-logo{width:220px;height:52px;object-fit:contain;object-position:left center;display:block;flex:0 0 220px}.brand-title{font-family:Manrope,sans-serif;font-size:18px;font-weight:800;color:var(--green)}.brand-sub{font-size:11px;color:var(--muted)}.logout{border:0;background:transparent;color:var(--green);font-weight:700;cursor:pointer;display:flex;align-items:center;gap:7px}.logout svg{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.8}
    main{max-width:1220px;margin:0 auto;padding:26px clamp(14px,3vw,32px) 40px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}.stat{min-height:92px;padding:18px;border:1px solid #dce8e2;border-radius:12px;background:#fff;display:flex;align-items:center;gap:14px;box-shadow:0 3px 12px rgba(11,51,40,.04)}.stat-icon{width:44px;height:44px;border-radius:50%;display:grid;place-items:center;background:#dff3e9;color:#0f7a68}.stat.pending .stat-icon{background:#fff1c9;color:#b77900}.stat.approved .stat-icon{background:#daf7e4;color:#15803d}.stat.rejected .stat-icon{background:#fde5e5;color:#c53030}.stat-icon svg{width:22px;height:22px;stroke:currentColor;fill:none;stroke-width:1.8}.stat-label{font-size:12px;color:var(--muted);font-weight:600}.stat strong{display:block;font-family:Manrope,sans-serif;font-size:25px;line-height:1.1;color:var(--ink)}
    .panel{margin-top:22px;padding:22px;border:1px solid #dce8e2;border-radius:14px;background:#fff;box-shadow:0 4px 18px rgba(11,51,40,.05)}.panel-title{display:flex;align-items:center;gap:10px;margin-bottom:16px;font-family:Manrope,sans-serif;font-size:18px;font-weight:800}.panel-title svg{width:24px;height:24px;stroke:var(--teal);fill:none;stroke-width:1.8}.alert{margin-bottom:14px;padding:11px 13px;border:1px solid #fecaca;border-radius:8px;background:#fff1f1;color:#991b1b;font-size:12px}.alert:empty{display:none}.table-wrap{overflow-x:auto;border:1px solid #e1e9e5;border-radius:9px}table{width:100%;min-width:980px;border-collapse:collapse;font-size:12px}th,td{padding:10px 11px;border-bottom:1px solid #edf1ef;text-align:left;white-space:nowrap}th{background:#f0f6f3;color:#52625a;font-weight:700}tr:hover td{background:#f8fcfa}.status{display:inline-flex;padding:3px 8px;border-radius:999px;background:#fff1c9;color:#92400e;font-size:10px;font-weight:700}.status.approved{background:#dff7e6;color:#166534}.status.rejected{background:#fee2e2;color:#991b1b}.view{border:1px solid #b9d8c6;border-radius:6px;background:#f3faf6;color:var(--green);padding:6px 9px;font-size:11px;font-weight:700;cursor:pointer}
    .details{margin-top:14px;padding:18px;border:1px solid #b9d8c6;border-left:4px solid var(--teal);border-radius:10px;background:#f8fcfa}.details:empty{display:none}.details-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 18px;font-size:12px}.details-grid b{color:var(--muted);font-weight:600}.detail-name{font-family:Manrope,sans-serif;font-size:16px;font-weight:800;margin-bottom:12px}.actions{display:flex;gap:10px;margin-top:16px}.approve,.reject{height:38px;padding:0 15px;border-radius:7px;font-weight:700;cursor:pointer;display:inline-flex;align-items:center;gap:7px}.approve{border:0;background:#15803d;color:#fff}.reject{border:1px solid #dc2626;background:#fff;color:#dc2626}.approve svg,.reject svg{width:17px;height:17px;stroke:currentColor;fill:none;stroke-width:2}
    @media(max-width:900px){.stats{grid-template-columns:repeat(2,1fr)}.admin-logo{width:180px;height:46px;flex-basis:180px}}@media(max-width:600px){.top{height:auto;min-height:68px;padding:10px 12px}.brand{gap:9px}.admin-logo{width:135px;height:38px;flex-basis:135px}.brand-title{font-size:14px}.brand-sub{display:none}.logout span{display:none}main{padding:18px 10px}.stats{grid-template-columns:1fr 1fr;gap:8px}.stat{min-height:78px;padding:12px}.stat-icon{width:38px;height:38px}.panel{padding:14px}.panel-title{font-size:16px}.details-grid{grid-template-columns:1fr}.actions{flex-direction:column}.approve,.reject{width:100%;justify-content:center}.table-wrap{margin-right:-14px}}
  </style>
</head>
<body>
  <header class="top"><div class="brand"><img class="admin-logo" src="/static/ca-desk-logo-admin.png" alt="CA Desk"><div><div class="brand-title">CA Desk</div><div class="brand-sub">Platform Administration</div></div></div><button class="logout" id="logout" type="button"><svg viewBox="0 0 24 24"><path d="M10 17l5-5-5-5M15 12H3M21 3v18"/></svg><span>Logout</span></button></header>
  <main>
    <div class="stats">
      <div class="stat"><div class="stat-icon"><svg viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg></div><div><div class="stat-label">Total requests</div><strong id="total">0</strong></div></div>
      <div class="stat pending"><div class="stat-icon"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></div><div><div class="stat-label">Pending</div><strong id="pending">0</strong></div></div>
      <div class="stat approved"><div class="stat-icon"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m7 12 3 3 7-7"/></svg></div><div><div class="stat-label">Approved</div><strong id="approved">0</strong></div></div>
      <div class="stat rejected"><div class="stat-icon"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m8 8 8 8M16 8l-8 8"/></svg></div><div><div class="stat-label">Rejected</div><strong id="rejected">0</strong></div></div>
    </div>
    <section class="panel">
      <div class="panel-title"><svg viewBox="0 0 24 24"><path d="M3 21h18M5 21V7l7-4 7 4v14M9 21v-5h6v5"/><path d="M9 10h1M14 10h1M9 14h1M14 14h1"/></svg>Firm Registration Requests</div>
      <div class="alert" id="status" role="status" aria-live="polite"></div>
      <div class="table-wrap"><table><thead><tr><th>CA name</th><th>Firm name</th><th>Email</th><th>Phone</th><th>City</th><th>Registration number</th><th>Submitted</th><th>Status</th><th>Action</th></tr></thead><tbody id="rows"></tbody></table></div>
      <div class="details" id="details" hidden></div>
    </section>
  </main>
  <script>
    const csrf=()=>{const c=document.cookie.split("; ").find(x=>x.startsWith("pa_csrf="));return c?decodeURIComponent(c.split("=")[1]):""};const status=document.getElementById("status"),rows=document.getElementById("rows"),details=document.getElementById("details");let requests=[];
    async function load(){status.className="alert";status.textContent="Loading...";try{const r=await fetch("/api/admin/registration-requests");const d=await r.json();if(!r.ok)throw new Error(d.detail||"Unable to load.");requests=d.requests||[];total.textContent=requests.length;pending.textContent=requests.filter(x=>x.status==="pending").length;approved.textContent=requests.filter(x=>x.status==="approved").length;rejected.textContent=requests.filter(x=>x.status==="rejected").length;rows.textContent="";requests.forEach(x=>{const tr=document.createElement("tr");const values=[x.ca_name,x.firm_name,x.email,x.phone,x.city,x.registration_number,x.submitted_at?new Date(x.submitted_at).toLocaleString(): ""];values.forEach(value=>{const td=document.createElement("td");td.textContent=String(value||"");tr.appendChild(td)});const statusTd=document.createElement("td");const statusSpan=document.createElement("span");const statusClass=["pending","approved","rejected"].includes(x.status)?x.status:"";statusSpan.className="status "+statusClass;statusSpan.textContent=x.status||"";statusTd.appendChild(statusSpan);tr.appendChild(statusTd);const actionTd=document.createElement("td");const view=document.createElement("button");view.className="view";view.textContent="View Details";view.onclick=()=>{details.hidden=false;details.textContent="";const name=document.createElement("div");name.className="detail-name";name.textContent=x.ca_name||"";const grid=document.createElement("div");grid.className="details-grid";const detail=(label,value)=>{const div=document.createElement("div");const b=document.createElement("b");b.textContent=label;div.append(b,document.createElement("br"),document.createTextNode(String(value||"")));grid.appendChild(div)};detail("Firm",x.firm_name);detail("Email",x.email);detail("Phone",x.phone);detail("City / State",`${x.city||""}, ${x.state||""}`);detail("Registration number",x.registration_number);detail("Website",x.website||"—");detail("Status",x.status);details.append(name,grid);if(x.status==="pending"){const actions=document.createElement("div");actions.className="actions";const approve=document.createElement("button");approve.className="approve";approve.innerHTML='<svg viewBox="0 0 24 24"><path d="m5 12 4 4L19 6"/></svg>Approve';approve.onclick=()=>approveRequest(x.id);const reject=document.createElement("button");reject.className="reject";reject.innerHTML='<svg viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>Reject';reject.onclick=()=>rejectRequest(x.id);actions.append(approve,reject);details.append(actions)}};actionTd.appendChild(view);tr.appendChild(actionTd);rows.appendChild(tr)});status.textContent="";}catch(e){status.className="alert";status.textContent=e.message}}
    async function approveRequest(id){if(!confirm("Approve and provision this firm?"))return;status.className="alert";status.textContent="Provisioning...";try{const r=await fetch(`/api/admin/registration-requests/${id}/approve`,{method:"POST",headers:{"X-CSRF-Token":csrf()}});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Approval failed.");status.textContent="Request approved and provisioned.";load();}catch(e){status.className="alert";status.textContent=e.message}}
    async function rejectRequest(id){const reason=prompt("Optional rejection reason:")||"";status.className="alert";status.textContent="Rejecting...";try{const r=await fetch(`/api/admin/registration-requests/${id}/reject`,{method:"POST",headers:{"Content-Type":"application/json","X-CSRF-Token":csrf()},body:JSON.stringify({reason})});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Rejection failed.");status.textContent="Request rejected.";load();}catch(e){status.className="alert";status.textContent=e.message}}
    document.getElementById("logout").onclick=async()=>{await fetch("/api/platform-admin/logout",{method:"POST",headers:{"X-CSRF-Token":csrf()}});location.reload()};
    load();
  </script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
async def web_chat(request: Request):
    """Serve login or the authenticated responsive CA Desk interface."""
    temp_response = Response()
    try:
        staff = await get_current_staff(request, temp_response)
    except auth.AuthError:
        return HTMLResponse(STAFF_LOGIN_DESIGN)

    html = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <meta name="theme-color" content="#0b3328">
  <title>CA Desk | Document Assistant</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@600;700;800&display=swap" rel="stylesheet">
  <script src="https://cdn.jsdelivr.net/npm/marked/marked.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/dompurify@3.2.6/dist/purify.min.js"></script>
  <style>
    /* -----------------------------------------------------------------------
       1. DESIGN TOKENS & RESET
       ----------------------------------------------------------------------- */
    :root {
      --green-950: #092b22;
      --green-900: #0b3328;
      --green-800: #124536;
      --green-700: #0f5c43;
      --green-600: #146c50;
      --green-500: #2b8a67;
      --green-100: #e7f2ec;
      --green-50: #f3f8f5;

      --canvas: #f7f9f8;
      --surface: #ffffff;
      --surface-subtle: #f8faf9;
      --table-head: #f0f4f2;

      --ink: #1a2620;
      --ink-secondary: #435249;
      --muted: #68766e;
      --border: #dde3df;
      --border-soft: #eaeeeb;

      --amber-text: #92400e;
      --amber-bg: #fef3c7;
      --amber-border: #fde68a;

      --green-text: #166534;
      --green-bg: #dcfce7;
      --green-border: #bbf7d0;

      --completed-text: #065f46;
      --completed-bg: #d1fae5;
      --completed-border: #a7f3d0;

      --blue-text: #075985;
      --blue-bg: #e0f2fe;
      --blue-border: #bae6fd;

      --red-text: #991b1b;
      --red-bg: #fee2e2;
      --red-border: #fecaca;

      --failed-text: #7f1d1d;
      --failed-bg: #fecaca;
      --failed-border: #f87171;

      --neutral-text: #47554d;
      --neutral-bg: #f1f4f2;
      --neutral-border: #dce3df;

      --radius-sm: 4px;
      --radius-md: 6px;
      --radius-lg: 8px;
      --radius-xl: 10px;

      --shadow-xs: 0 1px 2px rgba(11, 51, 40, 0.04);
      --shadow-sm: 0 1px 3px rgba(11, 51, 40, 0.06), 0 4px 12px rgba(11, 51, 40, 0.03);
      --shadow-drawer: 8px 0 28px rgba(5, 22, 17, 0.24);
    }

    *,
    *::before,
    *::after {
      box-sizing: border-box;
    }

    html,
    body {
      width: 100%;
      max-width: 100%;
      height: 100%;
      margin: 0;
      padding: 0;
      overflow: hidden;
    }

    body {
      font-family: "DM Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif;
      font-size: 14px;
      line-height: 1.5;
      color: var(--ink);
      background: var(--canvas);
      -webkit-font-smoothing: antialiased;
    }

    button,
    input,
    textarea {
      font: inherit;
      color: inherit;
    }

    button {
      -webkit-tap-highlight-color: transparent;
    }

    svg {
      display: block;
      flex-shrink: 0;
    }

    :focus-visible {
      outline: 2px solid var(--green-500);
      outline-offset: 2px;
    }

    /* -----------------------------------------------------------------------
       2. APP SHELL & SIDEBAR
       ----------------------------------------------------------------------- */
    .app {
      width: 100%;
      height: 100vh;
      height: 100dvh;
      min-height: 0;
      display: grid;
      grid-template-columns: 230px minmax(0, 1fr);
      overflow: hidden;
    }

    .sidebar {
      height: 100vh;
      height: 100dvh;
      min-height: 0;
      background: var(--green-900);
      color: #f3f7f4;
      display: flex;
      flex-direction: column;
      padding: 18px 0 14px;
      overflow-y: auto;
      border-right: 1px solid rgba(255, 255, 255, 0.08);
      scrollbar-width: thin;
      scrollbar-color: rgba(255, 255, 255, 0.18) transparent;
    }

    .brand {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 10px;
      padding: 2px 14px 10px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.1);
    }

    .brand-main {
      display: flex;
      align-items: center;
      gap: 0;
      min-width: 0;
      width: 100%;
    }

    .brand-logo-container {
      width: 100%;
      padding: 10px 12px;
      border-radius: 8px;
      background: #ffffff;
      display: grid;
      place-items: center;
      box-shadow: 0 2px 8px rgba(5, 22, 17, 0.12);
    }

    .brand-logo {
      width: 100%;
      max-width: 176px;
      height: auto;
      border-radius: 0;
      background: transparent;
      color: var(--green-900);
      display: grid;
      place-items: center;
      font-family: "Manrope", sans-serif;
      font-size: 16px;
      font-weight: 800;
      letter-spacing: -0.04em;
      object-fit: contain;
    }

    .brand-title {
      font-family: "Manrope", sans-serif;
      font-size: 16px;
      font-weight: 800;
      line-height: 1.2;
      color: #ffffff;
      display: none;
    }

    .brand-sub {
      font-size: 11px;
      color: #abc1b6;
      margin-top: 2px;
      white-space: nowrap;
      display: none;
    }

    .drawer-close {
      display: none;
      width: 32px;
      height: 32px;
      border: 1px solid rgba(255, 255, 255, 0.16);
      border-radius: var(--radius-md);
      background: transparent;
      color: #e2ede7;
      align-items: center;
      justify-content: center;
      cursor: pointer;
    }

    .drawer-close:hover {
      background: rgba(255, 255, 255, 0.08);
    }

    .nav-label {
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.1em;
      text-transform: uppercase;
      color: #8ca89a;
      margin: 30px 14px 8px;
    }

    .nav {
      display: grid;
      gap: 3px;
    }

    .nav-item {
      position: relative;
      width: 100%;
      border: 0;
      background: transparent;
      color: #d4e2da;
      text-align: left;
      display: flex;
      align-items: center;
      gap: 11px;
      padding: 11px 14px;
      border-radius: 0;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
      transition: background-color 0.15s ease, color 0.15s ease;
    }

    .nav-item:hover {
      background: rgba(255, 255, 255, 0.07);
      color: #ffffff;
    }

    .nav-item.active {
      background: var(--green-800);
      color: #ffffff;
      font-weight: 600;
    }

    .nav-item.active::before {
      content: "";
      position: absolute;
      left: 0;
      top: 7px;
      bottom: 7px;
      width: 3px;
      border-radius: 0 3px 3px 0;
      background: #67c497;
    }

    .nav-icon {
      width: 18px;
      height: 18px;
      display: grid;
      place-items: center;
      flex: 0 0 18px;
      opacity: 0.9;
    }

    .nav-icon svg {
      width: 17px;
      height: 17px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.75;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .sidebar-spacer {
      flex: 1;
      min-height: 20px;
    }

    .firm-card {
      border: 0;
      background: rgba(255, 255, 255, 0.05);
      border-radius: 0;
      padding: 10px 14px;
      display: flex;
      align-items: center;
      gap: 10px;
      color: #ffffff;
      width: calc(100% - 28px);
      margin: 0 14px;
    }

    .firm-symbol {
      width: 32px;
      height: 32px;
      flex: 0 0 32px;
      border-radius: var(--radius-md);
      background: rgba(255, 255, 255, 0.1);
      display: grid;
      place-items: center;
      color: #cfe4d8;
    }

    .firm-symbol svg {
      width: 16px;
      height: 16px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.75;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .firm-meta {
      min-width: 0;
      flex: 1;
    }

    .firm-name {
      font-size: 12px;
      font-weight: 700;
      color: #ffffff;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .firm-caption {
      font-size: 11px;
      color: #aac0b4;
      margin-top: 1px;
    }

    .profile {
      display: flex;
      align-items: center;
      gap: 10px;
      margin-top: 12px;
      margin-left: 14px;
      margin-right: 14px;
      padding: 12px 0 2px;
      border-top: 1px solid rgba(255, 255, 255, 0.1);
    }

    .profile-avatar {
      width: 32px;
      height: 32px;
      flex: 0 0 32px;
      display: grid;
      place-items: center;
      border-radius: var(--radius-md);
      background: #e1efe7;
      color: var(--green-900);
      font-family: "Manrope", sans-serif;
      font-size: 11px;
      font-weight: 800;
    }

    .profile-meta {
      min-width: 0;
      flex: 1;
    }

    .profile-name {
      font-size: 12px;
      font-weight: 600;
      color: #f4f8f5;
    }

    .profile-role {
      font-size: 11px;
      color: #a3baae;
      margin-top: 1px;
    }

    .profile-logout {
      margin-top: 6px;
      padding: 0;
      border: 0;
      background: transparent;
      color: #bfe0d1;
      font-size: 11px;
      font-weight: 700;
      cursor: pointer;
    }

    .mobile-overlay {
      display: none;
    }

    /* -----------------------------------------------------------------------
       3. MAIN WORKSPACE & TOPBAR
       ----------------------------------------------------------------------- */
    .main {
      height: 100vh;
      height: 100dvh;
      min-height: 0;
      min-width: 0;
      display: flex;
      flex-direction: column;
      overflow: hidden;
      background: var(--canvas);
    }

    .topbar {
      min-height: 78px;
      flex: 0 0 auto;
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 10px clamp(14px, 2.4vw, 24px);
      gap: 12px;
    }

    .topbar-left {
      display: flex;
      align-items: center;
      gap: 12px;
      min-width: 0;
    }

    .mobile-menu {
      display: none;
      width: 36px;
      height: 36px;
      flex: 0 0 36px;
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--surface);
      color: var(--ink);
      align-items: center;
      justify-content: center;
      cursor: pointer;
    }

    .mobile-menu:hover {
      background: var(--surface-subtle);
    }

    .topbar-title-group {
      min-width: 0;
    }

    .page-title {
      font-family: "Manrope", sans-serif;
      font-size: 20px;
      font-weight: 800;
      letter-spacing: -0.02em;
      color: var(--ink);
      line-height: 1.25;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .page-subtitle {
      font-size: 13px;
      color: var(--muted);
      margin-top: 2px;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .top-actions {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-shrink: 0;
    }

    .header-icon {
      width: 150px;
      height: 44px;
      flex: 0 0 150px;
      display: grid;
      place-items: center;
      color: var(--green-700);
    }

    .header-icon svg {
      width: 26px;
      height: 26px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.7;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .header-icon img {
      width: 150px;
      height: 44px;
      object-fit: contain;
      object-position: left center;
    }

    .admin-logo {
      width: 220px;
      height: auto;
      object-fit: contain;
      display: block;
    }

    .connection {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 5px 10px;
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--surface-subtle);
      font-size: 12px;
      font-weight: 600;
      color: var(--ink-secondary);
      white-space: nowrap;
    }

    .connection-dot {
      width: 7px;
      height: 7px;
      flex: 0 0 7px;
      border-radius: 50%;
      background: #1f8a52;
    }

    .connection.offline .connection-dot {
      background: #b91c1c;
    }

    .connection.checking .connection-dot {
      background: #b45309;
    }

    .mobile-menu svg,
    .drawer-close svg {
      width: 17px;
      height: 17px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.8;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    /* -----------------------------------------------------------------------
       4. CONTENT AREA & CONVERSATION FEED
       ----------------------------------------------------------------------- */
    .content {
      flex: 1;
      min-height: 0;
      min-width: 0;
      display: flex;
      flex-direction: column;
      padding: 0 clamp(12px, 2.2vw, 32px) calc(12px + env(safe-area-inset-bottom, 0px));
      overflow: hidden;
    }

    .client-documents-toolbar {
      flex: 0 0 auto;
      width: 100%;
      max-width: 1120px;
      margin: 14px auto 0;
      padding: 10px 12px;
      display: flex;
      align-items: center;
      gap: 12px;
      background: #edf8f1;
      border: 1px solid #b9d8c6;
      border-radius: 10px;
      box-shadow: 0 1px 2px rgba(11, 51, 40, 0.04);
    }

    .client-documents-heading {
      display: flex;
      align-items: center;
      gap: 9px;
      min-width: 175px;
      color: var(--green-900);
      font-family: "Manrope", sans-serif;
      font-size: 15px;
      font-weight: 800;
      white-space: nowrap;
    }

    .client-documents-heading svg {
      width: 22px;
      height: 22px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.8;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .client-documents-divider {
      width: 1px;
      height: 34px;
      background: #c6ddcf;
      flex: 0 0 1px;
    }

    .client-id-field {
      flex: 1 1 280px;
      min-width: 180px;
      height: 38px;
      padding: 0 12px;
      border: 1px solid #c9ded1;
      border-radius: 7px;
      background: #ffffff;
      color: var(--ink);
      outline: none;
    }

    .client-id-field:focus {
      border-color: var(--green-600);
      box-shadow: 0 0 0 3px rgba(20, 108, 80, 0.10);
    }

    .client-documents-action {
      position: relative;
      display: flex;
      align-items: stretch;
      flex: 0 0 auto;
    }

    .download-zip-main,
    .download-zip-arrow {
      min-height: 38px;
      border: 0;
      background: var(--green-900);
      color: #ffffff;
      font-weight: 700;
      cursor: pointer;
    }

    .download-zip-main {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 0 14px;
      border-radius: 7px 0 0 7px;
    }

    .download-zip-arrow {
      width: 34px;
      padding: 0;
      border-left: 1px solid rgba(255, 255, 255, 0.22);
      border-radius: 0 7px 7px 0;
      display: grid;
      place-items: center;
    }

    .download-zip-main svg,
    .download-zip-arrow svg {
      width: 17px;
      height: 17px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.8;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .download-zip-main:disabled,
    .download-zip-arrow:disabled {
      opacity: 0.65;
      cursor: wait;
    }

    .client-documents-menu {
      position: absolute;
      top: calc(100% + 7px);
      right: 0;
      z-index: 20;
      width: 230px;
      padding: 6px;
      border: 1px solid var(--border);
      border-radius: 8px;
      background: #ffffff;
      box-shadow: 0 12px 30px rgba(9, 43, 34, 0.16);
    }

    .client-documents-menu[hidden] {
      display: none;
    }

    .client-documents-menu button {
      width: 100%;
      border: 0;
      border-radius: 6px;
      background: transparent;
      color: var(--ink);
      padding: 9px 10px;
      text-align: left;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
    }

    .client-documents-menu button:hover {
      background: var(--green-50);
      color: var(--green-900);
    }

    .client-documents-status {
      flex: 0 0 100%;
      min-height: 18px;
      color: var(--muted);
      font-size: 12px;
      padding-left: 187px;
    }

    .client-documents-panel {
      flex: 0 0 auto;
      width: 100%;
      max-width: 1120px;
      margin: 10px auto 0;
      padding: 14px;
      border: 1px solid var(--border);
      border-radius: 10px;
      background: #ffffff;
      box-shadow: var(--shadow-xs);
    }

    .client-documents-panel[hidden] {
      display: none;
    }

    .client-documents-panel-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 10px;
    }

    .client-documents-panel-title {
      font-family: "Manrope", sans-serif;
      font-size: 14px;
      font-weight: 800;
      color: var(--ink);
    }

    .client-documents-panel-close {
      border: 0;
      background: transparent;
      color: var(--muted);
      font-size: 20px;
      cursor: pointer;
    }

    .client-documents-table-wrap {
      overflow-x: auto;
    }

    .client-documents-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 12.5px;
    }

    .client-documents-table th,
    .client-documents-table td {
      padding: 9px 10px;
      border-bottom: 1px solid var(--border-soft);
      text-align: left;
      white-space: nowrap;
    }

    .client-documents-table th {
      background: var(--table-head);
      color: var(--muted);
      font-weight: 700;
    }

    .client-document-download {
      border: 1px solid #b9d8c6;
      border-radius: 5px;
      background: var(--green-50);
      color: var(--green-900);
      padding: 5px 8px;
      font-size: 11.5px;
      font-weight: 700;
      cursor: pointer;
    }

    .conversation {
      flex: 1;
      min-height: 0;
      min-width: 0;
      width: 100%;
      max-width: 1120px;
      margin: 0 auto;
      overflow-y: auto;
      overflow-x: hidden;
      overscroll-behavior: contain;
      padding: 22px 4px 20px;
      scroll-behavior: smooth;
      scrollbar-width: thin;
      scrollbar-color: #c5cec8 transparent;
    }

    .conversation::-webkit-scrollbar {
      width: 7px;
    }

    .conversation::-webkit-scrollbar-thumb {
      background: #c3ccc6;
      border-radius: 6px;
    }

    .message-row {
      display: flex;
      align-items: flex-start;
      gap: 11px;
      width: 100%;
      min-width: 0;
      margin: 0 0 18px;
    }

    .message-row.user {
      justify-content: flex-end;
    }

    .assistant-avatar {
      width: 34px;
      height: 34px;
      flex: 0 0 34px;
      border-radius: var(--radius-lg);
      background: transparent;
      color: #ffffff;
      display: grid;
      place-items: center;
      font-family: "Manrope", sans-serif;
      font-size: 11px;
      font-weight: 800;
      letter-spacing: 0.02em;
      margin-top: 2px;
      object-fit: contain;
      padding: 0;
      object-fit: contain;
    }

    .assistant-wrap {
      flex: 1;
      min-width: 0;
      max-width: min(100%, 920px);
    }

    .user-wrap {
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 4px;
      min-width: 0;
      max-width: min(78%, 720px);
    }

    .user-line {
      display: flex;
      align-items: flex-end;
      gap: 8px;
      min-width: 0;
      max-width: 100%;
    }

    .user-avatar {
      width: 34px;
      height: 34px;
      flex: 0 0 34px;
      border-radius: 50%;
      background-color: #064E3B;
      background-image: url("/static/user-avatar-base.png");
      background-size: cover;
      background-position: center;
      color: #ffffff;
      display: grid;
      place-items: center;
      font-size: 11px;
      font-weight: 800;
      font-family: "Manrope", sans-serif;
      text-shadow: 0 1px 2px rgba(0, 0, 0, 0.35);
    }

    .message-meta {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      margin: 0 0 6px 2px;
      font-size: 11px;
      color: var(--muted);
      font-variant-numeric: tabular-nums;
    }

    .message-meta strong {
      font-size: 12px;
      font-weight: 700;
      color: var(--ink);
    }

    .message-meta.user-meta {
      margin: 0 36px 0 0;
      white-space: nowrap;
      font-size: 11px;
    }

    .bubble {
      min-width: 0;
      width: 100%;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-xl);
      padding: 14px 16px;
      box-shadow: var(--shadow-xs);
    }

    .welcome-bubble {
      max-width: 810px;
    }

    .user-bubble {
      min-width: 0;
      max-width: 100%;
      background: var(--green-100);
      border: 1px solid #cce0d4;
      border-radius: var(--radius-xl);
      padding: 10px 14px;
      color: #163024;
      font-size: 13.5px;
      line-height: 1.5;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .status-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 2px 8px;
      border-radius: var(--radius-sm);
      border: 1px solid transparent;
      font-size: 10.5px;
      font-weight: 700;
      line-height: 1.3;
      white-space: nowrap;
    }

    .status-chip.success {
      background: var(--completed-bg);
      color: var(--completed-text);
      border-color: var(--completed-border);
    }

    .status-chip.pending {
      background: var(--amber-bg);
      color: var(--amber-text);
      border-color: var(--amber-border);
    }

    .status-chip.error {
      background: var(--red-bg);
      color: var(--red-text);
      border-color: var(--red-border);
    }

    .welcome-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 12px;
    }

    .quick-prompt {
      border: 1px solid var(--border);
      background: var(--surface-subtle);
      color: var(--ink-secondary);
      border-radius: var(--radius-md);
      padding: 6px 11px;
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
      transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
    }

    .quick-prompt:hover {
      border-color: #b7cbc0;
      background: var(--green-50);
      color: var(--green-900);
    }

    /* -----------------------------------------------------------------------
       5. STRUCTURED RESPONSE CARDS & DETAIL LISTS
       ----------------------------------------------------------------------- */
    .response-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      gap: 12px;
      width: 100%;
      min-width: 0;
    }

    .response-card {
      min-width: 0;
      width: 100%;
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      background: var(--surface);
      padding: 12px 14px;
    }

    .response-card.full,
    .response-card:has(.data-table-wrap) {
      grid-column: 1 / -1;
    }

    .card-title {
      display: flex;
      align-items: center;
      gap: 7px;
      font-family: "Manrope", sans-serif;
      font-size: 12.5px;
      font-weight: 700;
      color: var(--ink);
      margin: 0 0 10px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--border-soft);
    }

    .card-title-icon {
      width: 15px;
      height: 15px;
      color: var(--green-700);
      display: grid;
      place-items: center;
      flex: 0 0 15px;
    }

    .card-title-icon svg {
      width: 14px;
      height: 14px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.9;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .card-section-stack {
      display: flex;
      flex-direction: column;
      gap: 10px;
      min-width: 0;
    }

    .detail-list {
      margin: 0;
      display: grid;
      gap: 0;
    }

    .detail-row {
      display: grid;
      grid-template-columns: minmax(110px, 34%) minmax(0, 1fr);
      gap: 10px;
      padding: 7px 2px;
      border-bottom: 1px solid var(--border-soft);
      font-size: 12.5px;
      line-height: 1.4;
      align-items: start;
    }

    .detail-row:last-child {
      border-bottom: 0;
      padding-bottom: 2px;
    }

    .detail-row:first-child {
      padding-top: 2px;
    }

    .detail-row dt {
      color: var(--muted);
      font-weight: 500;
      overflow-wrap: break-word;
    }

    .detail-row dd {
      margin: 0;
      color: var(--ink);
      font-weight: 500;
      overflow-wrap: anywhere;
      word-break: break-word;
      white-space: pre-wrap;
    }

    .detail-row a {
      color: var(--green-700);
      text-decoration: underline;
      text-underline-offset: 2px;
    }

    /* -----------------------------------------------------------------------
       6. DATA TABLES & HORIZONTAL/VERTICAL SCROLLING
       ----------------------------------------------------------------------- */
    .data-table-wrap {
      width: 100%;
      max-width: 100%;
      max-height: 360px;
      overflow: auto;
      -webkit-overflow-scrolling: touch;
      border: 1px solid var(--border);
      border-radius: var(--radius-md);
      background: var(--surface);
      scrollbar-width: thin;
      scrollbar-color: #bcc8c1 #f4f7f5;
    }

    .data-table-wrap::-webkit-scrollbar {
      width: 7px;
      height: 7px;
    }

    .data-table-wrap::-webkit-scrollbar-track {
      background: #f4f7f5;
    }

    .data-table-wrap::-webkit-scrollbar-thumb {
      background: #b9c6be;
      border-radius: 6px;
    }

    .data-table {
      width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      font-size: 12.5px;
      line-height: 1.4;
      color: var(--ink);
      font-variant-numeric: tabular-nums;
    }

    .data-table.cols-4 {
      min-width: 540px;
    }

    .data-table.cols-5 {
      min-width: 620px;
    }

    .data-table.cols-6 {
      min-width: 700px;
    }

    .data-table.cols-wide {
      min-width: 900px;
    }

    .data-table thead th {
      position: sticky;
      top: 0;
      z-index: 2;
      background: var(--table-head);
      color: var(--ink-secondary);
      font-weight: 700;
      font-size: 11.5px;
      letter-spacing: 0.01em;
      text-align: left;
      padding: 9px 12px;
      border-bottom: 1px solid var(--border);
      white-space: nowrap;
    }

    .data-table tbody td {
      padding: 9px 12px;
      border-bottom: 1px solid var(--border-soft);
      vertical-align: middle;
      color: var(--ink);
    }

    .data-table tbody tr:last-child td {
      border-bottom: 0;
    }

    .data-table tbody tr:hover td {
      background: #f7faf8;
    }

    .data-table .cell-nowrap {
      white-space: nowrap;
    }

    .data-table .cell-id {
      font-weight: 600;
      color: var(--green-900);
      white-space: nowrap;
    }

    .data-table .cell-wrap {
      min-width: 160px;
      max-width: 300px;
      white-space: normal;
      overflow-wrap: break-word;
      word-break: normal;
    }

    .data-table .cell-num {
      text-align: right;
      white-space: nowrap;
      font-weight: 600;
      font-variant-numeric: tabular-nums;
    }

    .data-table .cell-code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 11.5px;
      background: #f2f5f3;
      padding: 2px 6px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border-soft);
      display: inline-block;
      max-width: 240px;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      vertical-align: middle;
    }


.missing-value {
  display: inline-block;
  color: #87928b;
  font-size: 12px;
  font-style: italic;
  font-weight: 500;
  white-space: nowrap;
}


    .data-table .col-right {
      text-align: right;
    }

    /* -----------------------------------------------------------------------
       7. STATUS BADGES
       ----------------------------------------------------------------------- */
    .badge {
      display: inline-flex;
      align-items: center;
      padding: 2px 8px;
      border-radius: var(--radius-sm);
      border: 1px solid transparent;
      font-size: 11px;
      font-weight: 600;
      line-height: 1.35;
      white-space: nowrap;
    }

    .badge.pending {
      background: var(--amber-bg);
      color: var(--amber-text);
      border-color: var(--amber-border);
    }

    .badge.verified {
      background: var(--green-bg);
      color: var(--green-text);
      border-color: var(--green-border);
    }

    .badge.completed {
      background: var(--completed-bg);
      color: var(--completed-text);
      border-color: var(--completed-border);
    }

    .badge.submitted {
      background: var(--blue-bg);
      color: var(--blue-text);
      border-color: var(--blue-border);
    }

    .badge.rejected {
      background: var(--red-bg);
      color: var(--red-text);
      border-color: var(--red-border);
    }

    .badge.failed {
      background: var(--failed-bg);
      color: var(--failed-text);
      border-color: var(--failed-border);
    }

    .badge.neutral {
      background: var(--neutral-bg);
      color: var(--neutral-text);
      border-color: var(--neutral-border);
    }

    /* -----------------------------------------------------------------------
       8. PROSE & MARKDOWN FALLBACK
       ----------------------------------------------------------------------- */
    .plain-response {
      font-size: 13.5px;
      line-height: 1.6;
      color: var(--ink-secondary);
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .plain-response p {
      margin: 0 0 8px;
    }

    .plain-response p:last-child {
      margin-bottom: 0;
    }

    .plain-response h1,
    .plain-response h2,
    .plain-response h3,
    .plain-response h4 {
      font-family: "Manrope", sans-serif;
      font-size: 13.5px;
      font-weight: 700;
      color: var(--ink);
      margin: 12px 0 6px;
    }

    .plain-response ul,
    .plain-response ol {
      padding-left: 20px;
      margin: 6px 0;
    }

    .plain-response li {
      margin: 3px 0;
    }

    .plain-response strong {
      color: var(--ink);
      font-weight: 600;
    }

    .plain-response code {
      background: #eff3f0;
      padding: 1px 5px;
      border-radius: var(--radius-sm);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px;
      color: var(--green-900);
    }

    .plain-response pre {
      margin: 8px 0;
      padding: 12px;
      border-radius: var(--radius-md);
      background: #172620;
      color: #edf4f0;
      overflow-x: auto;
      font-size: 12px;
      line-height: 1.5;
    }

    .plain-response pre code {
      background: transparent;
      color: inherit;
      padding: 0;
      font-size: inherit;
    }

    .plain-response blockquote {
      margin: 8px 0;
      padding: 6px 12px;
      border-left: 3px solid var(--green-500);
      background: var(--green-50);
      color: var(--ink-secondary);
      border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
    }

    .plain-response a {
      color: var(--green-700);
      text-decoration: underline;
      text-underline-offset: 2px;
    }

    /* -----------------------------------------------------------------------
       9. HUMAN APPROVAL CARD
       ----------------------------------------------------------------------- */
    .approval-card {
      margin: 0 0 18px 45px;
      max-width: 780px;
      border: 1px solid #e6d4a4;
      border-left: 3px solid #c2820a;
      border-radius: var(--radius-lg);
      background: #fffdf7;
      padding: 14px 16px;
      box-shadow: var(--shadow-xs);
    }

    .approval-card.resolved {
      border-color: var(--border);
      border-left-color: var(--green-600);
      background: var(--surface-subtle);
    }

    .approval-card.resolved.rejected {
      border-left-color: #b91c1c;
    }

    .approval-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
      margin-bottom: 6px;
    }

    .approval-heading {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      font-family: "Manrope", sans-serif;
      font-size: 13px;
      font-weight: 700;
      color: #7c4a03;
    }

    .approval-card.resolved .approval-heading {
      color: var(--ink);
    }

    .approval-heading svg {
      width: 15px;
      height: 15px;
      stroke: currentColor;
      fill: none;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .approval-copy {
      font-size: 12.5px;
      color: #6b5f47;
      line-height: 1.5;
      margin: 0 0 10px;
    }

    .approval-note {
      margin-top: 8px;
      font-size: 11.5px;
      color: var(--muted);
    }

    .approval-details {
      border: 1px solid #ece3c9;
      border-radius: var(--radius-md);
      background: var(--surface);
      padding: 11px 14px;
    }

    .approval-card.resolved .approval-details {
      border-color: var(--border);
    }

    .approval-actions {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      margin-top: 12px;
    }

    .btn-approve,
    .btn-reject {
      min-height: 36px;
      padding: 0 15px;
      border-radius: var(--radius-md);
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: background-color 0.15s ease, opacity 0.15s ease;
    }

    .btn-approve {
      border: 1px solid var(--green-700);
      background: var(--green-700);
      color: #ffffff;
    }

    .btn-approve:hover:not(:disabled) {
      background: var(--green-800);
    }

    .btn-reject {
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--ink-secondary);
    }

    .btn-reject:hover:not(:disabled) {
      background: var(--red-bg);
      border-color: var(--red-border);
      color: var(--red-text);
    }

    .btn-approve:disabled,
    .btn-reject:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }

    /* -----------------------------------------------------------------------
       10. COMPOSER & TYPING INDICATOR
       ----------------------------------------------------------------------- */
    .composer-shell {
      flex: 0 0 auto;
      width: 100%;
      max-width: 1120px;
      margin: 0 auto;
    }

    .notice {
      min-height: 18px;
      padding: 2px 4px 4px;
      font-size: 11.5px;
      color: var(--muted);
    }

    .composer-area {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-xl);
      box-shadow: var(--shadow-sm);
      padding: 6px 8px;
      display: flex;
      align-items: flex-end;
      gap: 8px;
    }

    .composer-area:focus-within {
      border-color: #93b8a5;
    }

    .attach-button {
      width: 36px;
      height: 36px;
      flex: 0 0 36px;
      border: 0;
      border-radius: var(--radius-md);
      background: transparent;
      color: var(--muted);
      display: grid;
      place-items: center;
      cursor: pointer;
      opacity: 1;
    }

    .attach-button svg {
      width: 18px;
      height: 18px;
      stroke: currentColor;
      fill: none;
      stroke-width: 1.8;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .upload-dialog {
      width: min(440px, calc(100vw - 32px));
      padding: 0;
      border: 1px solid var(--border);
      border-radius: 10px;
      color: var(--ink);
      box-shadow: 0 24px 64px rgba(9, 43, 34, .22);
    }

    .upload-dialog::backdrop {
      background: rgba(9, 43, 34, .45);
    }

    .upload-form {
      display: grid;
      gap: 14px;
      padding: 22px;
    }

    .upload-heading {
      display: flex;
      align-items: center;
      justify-content: space-between;
      font-family: Manrope, sans-serif;
      font-size: 18px;
    }

    .upload-close {
      border: 0;
      background: transparent;
      color: var(--muted);
      font-size: 24px;
      cursor: pointer;
    }

    .upload-form label {
      display: grid;
      gap: 6px;
      color: var(--ink-secondary);
      font-size: 13px;
      font-weight: 600;
    }

    .upload-form input,
    .upload-form select {
      min-height: 38px;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 6px;
      background: var(--surface);
      color: var(--ink);
    }

    .upload-help,
    .upload-status {
      color: var(--muted);
      font-size: 12px;
    }

    .upload-submit {
      min-height: 40px;
      border: 0;
      border-radius: 6px;
      background: var(--green-700);
      color: #fff;
      font-weight: 700;
      cursor: pointer;
    }

    .upload-submit:disabled {
      opacity: .65;
      cursor: wait;
    }

    .download-all-button {
      min-height: 38px;
      border: 1px solid var(--green-700);
      border-radius: 6px;
      background: var(--surface);
      color: var(--green-700);
      font-weight: 700;
      cursor: pointer;
    }

    .download-all-button:disabled {
      opacity: .65;
      cursor: wait;
    }

    .selected-files {
      display: grid;
      gap: 8px;
      max-height: 180px;
      overflow-y: auto;
    }

    .selected-file {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 8px 10px;
      border: 1px solid var(--border-soft);
      border-radius: 6px;
      background: var(--surface-subtle);
      font-size: 12px;
    }

    .selected-file-name {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .remove-file {
      flex: 0 0 auto;
      border: 0;
      background: transparent;
      color: var(--red-text);
      font-size: 12px;
      cursor: pointer;
    }

    .upload-result {
      padding: 6px 8px;
      border-radius: 5px;
      font-size: 12px;
    }

    .upload-result.success {
      background: var(--green-bg);
      color: var(--green-text);
    }

    .upload-result.failure {
      background: var(--red-bg);
      color: var(--red-text);
    }

    .composer-form {
      display: flex;
      align-items: flex-end;
      gap: 8px;
      flex: 1;
      min-width: 0;
    }

    .message-input {
      flex: 1;
      min-width: 0;
      min-height: 36px;
      max-height: 132px;
      border: 0;
      outline: 0;
      resize: none;
      background: transparent;
      color: var(--ink);
      font-size: 14px;
      line-height: 1.45;
      padding: 7px 4px;
      overflow-y: auto;
    }

    .message-input::placeholder {
      color: #829088;
    }

    .message-input:disabled {
      opacity: 0.65;
      cursor: not-allowed;
    }

    .send-button {
      height: 36px;
      padding: 0 14px;
      flex: 0 0 auto;
      border: 0;
      border-radius: var(--radius-md);
      background: var(--green-700);
      color: #ffffff;
      font-size: 12.5px;
      font-weight: 600;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      cursor: pointer;
      transition: background-color 0.15s ease, opacity 0.15s ease;
    }

    .send-button svg {
      width: 15px;
      height: 15px;
      stroke: currentColor;
      fill: none;
      stroke-width: 2;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    .send-button:hover:not(:disabled) {
      background: var(--green-800);
    }

    .send-button:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }

    .typing {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 3px 2px;
    }

    .typing span {
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: #6c8f7b;
      animation: pulse 1.1s infinite ease-in-out;
    }

    .typing span:nth-child(2) {
      animation-delay: 0.16s;
    }

    .typing span:nth-child(3) {
      animation-delay: 0.32s;
    }

    @keyframes pulse {
      0%, 70%, 100% {
        opacity: 0.35;
      }
      35% {
        opacity: 1;
      }
    }

    @media (prefers-reduced-motion: reduce) {
      .conversation {
        scroll-behavior: auto;
      }
      .typing span {
        animation: none;
        opacity: 0.7;
      }
      .sidebar,
      .nav-item,
      .quick-prompt,
      .btn-approve,
      .btn-reject,
      .send-button {
        transition: none;
      }
    }

    /* -----------------------------------------------------------------------
       11. RESPONSIVE BREAKPOINTS
       ----------------------------------------------------------------------- */
    @media (max-width: 1080px) {
      .app {
        grid-template-columns: 232px minmax(0, 1fr);
      }

      .sidebar {
        padding-left: 12px;
        padding-right: 12px;
      }

      .user-wrap {
        max-width: 86%;
      }

      .client-documents-toolbar {
        gap: 9px;
      }

      .client-documents-heading {
        min-width: 155px;
      }

      .client-documents-status {
        padding-left: 167px;
      }
    }

    @media (max-width: 768px) {
      .app {
        grid-template-columns: 1fr;
      }

      .sidebar {
        position: fixed;
        inset: 0 auto 0 0;
        z-index: 40;
        width: 276px;
        max-width: 84vw;
        transform: translateX(-105%);
        transition: transform 0.2s ease;
        box-shadow: var(--shadow-drawer);
      }

      .sidebar.open {
        transform: translateX(0);
      }

      .drawer-close {
        display: inline-flex;
      }

      .mobile-overlay.show {
        display: block;
        position: fixed;
        inset: 0;
        z-index: 35;
        background: rgba(6, 24, 18, 0.42);
      }

      .mobile-menu {
        display: inline-flex;
      }

      .topbar {
        min-height: 64px;
        padding: 8px 12px;
      }

      .page-title {
        font-size: 17px;
      }

      .page-subtitle {
        font-size: 12px;
        max-width: 48vw;
      }

      .connection {
        padding: 4px 8px;
        font-size: 11px;
      }

      .content {
        padding: 0 10px calc(10px + env(safe-area-inset-bottom, 0px));
      }

      .client-documents-toolbar {
        align-items: stretch;
        margin-top: 10px;
        padding: 10px;
      }

      .client-documents-heading {
        flex: 1 1 100%;
        min-width: 0;
      }

      .client-documents-divider {
        display: none;
      }

      .client-id-field {
        flex: 1 1 calc(100% - 190px);
        min-width: 160px;
      }

      .client-documents-status {
        padding-left: 0;
      }

      .conversation {
        padding: 14px 2px 16px;
      }

      .message-row {
        gap: 8px;
        margin-bottom: 14px;
      }

      .assistant-avatar {
        width: 30px;
        height: 30px;
        flex-basis: 30px;
        font-size: 10px;
      }

      .bubble {
        padding: 11px 12px;
      }

      .response-grid {
        grid-template-columns: 1fr;
        gap: 9px;
      }

      .response-card {
        padding: 10px 11px;
      }

      .detail-row {
        grid-template-columns: 1fr;
        gap: 2px;
      }

      .user-wrap {
        max-width: 92%;
      }

      .user-bubble {
        font-size: 13px;
        padding: 9px 12px;
      }

      .approval-card {
        margin-left: 0;
        padding: 12px;
      }

      .data-table {
        font-size: 12px;
      }

      .data-table thead th,
      .data-table tbody td {
        padding: 8px 10px;
      }

      .message-input {
        font-size: 16px;
      }

      .send-label {
        display: none;
      }

      .send-button {
        width: 38px;
        padding: 0;
      }
    }

    @media (max-width: 480px) {
      .page-subtitle {
        display: none;
      }

      .connection-text {
        display: none;
      }

      .connection {
        padding: 6px;
      }

      .content {
        padding-left: 8px;
        padding-right: 8px;
      }

      .user-wrap {
        max-width: 96%;
      }

      .header-icon {
        display: grid;
        width: 112px;
        height: 34px;
        flex-basis: 112px;
      }

      .header-icon img {
        width: 112px;
        height: 34px;
      }

      .attach-button {
        width: 30px;
        flex-basis: 30px;
      }

      .client-documents-toolbar {
        display: grid;
        grid-template-columns: 1fr;
        gap: 9px;
      }

      .client-documents-heading,
      .client-id-field,
      .client-documents-action,
      .client-documents-status {
        width: 100%;
        min-width: 0;
      }

      .client-documents-action {
        display: grid;
        grid-template-columns: 1fr 34px;
      }

      .client-documents-menu {
        right: 0;
        left: 0;
        width: auto;
      }

      .client-documents-panel {
        padding: 10px;
      }

      .composer-area {
        gap: 4px;
        padding: 5px 6px;
      }

      .approval-actions button {
        flex: 1 1 auto;
        justify-content: center;
      }
    }

    @media (max-height: 680px) and (min-width: 769px) {
      .sidebar {
        padding-top: 12px;
      }

      .brand {
        padding-bottom: 12px;
      }

      .nav-label {
        margin-top: 14px;
      }

      .nav-item {
        padding-top: 8px;
        padding-bottom: 8px;
      }
    }
  </style>
</head>
<body>
  <div class="app" id="app">
    <!-- Sidebar / Mobile Navigation Drawer -->
    <aside class="sidebar" id="sidebar" aria-label="Main navigation">
      <div class="brand">
        <div class="brand-main">
          <div class="brand-logo-container">
            <img class="brand-logo" src="/static/ca-desk-logo-sidebar.png" alt="CA Desk">
          </div>
          <div>
            <div class="brand-title">CA Desk</div>
            <div class="brand-sub">CA Firm Assistant</div>
          </div>
        </div>
        <button class="drawer-close" id="drawerClose" type="button" aria-label="Close navigation">
          <svg viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></svg>
        </button>
      </div>

      <div class="nav-label">Workspace</div>
      <nav class="nav" aria-label="Workspace sections">
        <button class="nav-item active" type="button" data-section="Assistant">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
          </span>
          <span>Assistant</span>
        </button>
        <button class="nav-item" type="button" data-section="Client Records">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg>
          </span>
          <span>Client Records</span>
        </button>
        <button class="nav-item" type="button" data-section="Document Tracking">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M9 15l2 2 4-4"/></svg>
          </span>
          <span>Document Tracking</span>
        </button>
        <button class="nav-item" type="button" data-section="Payment Status">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20M6 15h4"/></svg>
          </span>
          <span>Payment Status</span>
        </button>
        <button class="nav-item" type="button" data-section="Follow-ups">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18M8 14h3M8 18h6"/></svg>
          </span>
          <span>Follow-ups</span>
        </button>
        <button class="nav-item" type="button" data-section="Knowledge Base">
          <span class="nav-icon" aria-hidden="true">
            <svg viewBox="0 0 24 24"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>
          </span>
          <span>Knowledge Base</span>
        </button>
      </nav>

      <div class="sidebar-spacer"></div>

      <div class="firm-card">
        <span class="firm-symbol" aria-hidden="true">
          <svg viewBox="0 0 24 24"><path d="M3 21h18M5 21V7l7-4 7 4v14M9 21v-4h6v4"/></svg>
        </span>
        <div class="firm-meta">
          <div class="firm-name">{{FIRM_ID}} &middot; CA Firm Workspace</div>
          <div class="firm-caption">CA Firm Workspace</div>
        </div>
      </div>

      <div class="profile">
        <div class="profile-avatar" id="profileAvatar" aria-hidden="true"></div>
        <div class="profile-meta">
          <div class="profile-name" id="profileName">{{STAFF_NAME}}</div>
          <div class="profile-role">{{STAFF_ROLE}}</div>
          <button class="profile-logout" id="logoutButton" type="button">Logout</button>
        </div>
      </div>
    </aside>

    <div class="mobile-overlay" id="mobileOverlay" aria-hidden="true"></div>

    <!-- Main Workspace -->
    <main class="main">
      <header class="topbar">
        <div class="topbar-left">
          <button class="mobile-menu" id="mobileMenu" type="button" aria-label="Open navigation" aria-controls="sidebar" aria-expanded="false">
            <svg viewBox="0 0 24 24"><path d="M3 6h18M3 12h18M3 18h18"/></svg>
          </button>
          <div class="topbar-title-group">
            <div class="page-title">Document Assistant</div>
            <div class="page-subtitle">ITR/GST document collection, client records and follow-ups</div>
          </div>
        </div>

        <div class="top-actions">
          <div class="connection checking" id="connectionBadge" title="Backend service status">
            <span class="connection-dot" aria-hidden="true"></span>
            <span class="connection-text" id="connectionText">Checking...</span>
          </div>
        </div>
      </header>

      <section class="content">
        <div class="client-documents-toolbar" aria-label="Client documents toolbar">
          <div class="client-documents-heading">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M3 10h18"/></svg>
            <span>Client Documents</span>
          </div>
          <div class="client-documents-divider" aria-hidden="true"></div>
          <input class="client-id-field" id="clientDocumentsClientId" type="text" maxlength="100" placeholder="Enter Client ID (e.g., C0001)" aria-label="Client ID">
          <div class="client-documents-action">
            <button class="download-zip-main" id="downloadZipMain" type="button">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12M7 10l5 5 5-5M5 21h14"/></svg>
              <span>Download ZIP</span>
            </button>
            <button class="download-zip-arrow" id="downloadZipArrow" type="button" aria-label="Open document actions" aria-expanded="false">
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m7 10 5 5 5-5"/></svg>
            </button>
            <div class="client-documents-menu" id="clientDocumentsMenu" hidden>
              <button type="button" data-document-action="download-all">Download All Documents</button>
              <button type="button" data-document-action="view">View Client Documents</button>
            </div>
          </div>
          <div class="client-documents-status" id="clientDocumentsStatus" role="status" aria-live="polite"></div>
        </div>

        <div class="client-documents-panel" id="clientDocumentsPanel" hidden>
          <div class="client-documents-panel-header">
            <div class="client-documents-panel-title" id="clientDocumentsPanelTitle">Client Documents</div>
            <button class="client-documents-panel-close" id="clientDocumentsPanelClose" type="button" aria-label="Close client documents">&times;</button>
          </div>
          <div class="client-documents-table-wrap" id="clientDocumentsResults"></div>
        </div>

        <div class="conversation" id="messages" aria-live="polite" aria-relevant="additions">
          <div class="message-row">
            <img class="assistant-avatar" src="/static/ai-assistant-icon.png" alt="CA Desk AI Assistant">
            <div class="assistant-wrap">
              <div class="message-meta">
                <strong>CA Desk Assistant</strong>
                <span>Session ready</span>
                <span class="status-chip success">Ready</span>
              </div>
              <div class="bubble welcome-bubble">
                <div class="plain-response">
                  <p>Welcome to <strong>CA Desk</strong>. I can help you review client details, ITR/GST filing requirements, submitted and missing documents, payment records, and client follow-ups.</p>
                  <p>What would you like to check?</p>
                </div>
                <div class="welcome-actions" aria-label="Quick prompts">
                  <button class="quick-prompt" type="button" data-prompt="Show client details and filing requirements for ">Client details</button>
                  <button class="quick-prompt" type="button" data-prompt="List missing documents for ">Missing documents</button>
                  <button class="quick-prompt" type="button" data-prompt="Show payment status for ">Payment status</button>
                  <button class="quick-prompt" type="button" data-prompt="Draft a follow-up reminder for ">Draft follow-up</button>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="composer-shell">
          <div class="notice" id="notice" role="status" aria-live="polite"></div>
          <div class="composer-area">
            <button class="attach-button" id="uploadButton" type="button" aria-label="Upload a document" title="Upload a document">
              <svg viewBox="0 0 24 24"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>
            </button>
            <form class="composer-form" id="chatForm">
              <textarea
                class="message-input"
                id="messageInput"
                rows="1"
                placeholder="Ask about a client, filing requirement, missing document, or payment..."
                maxlength="4000"
                autocomplete="off"
                aria-label="Message"
              ></textarea>
              <button class="send-button" id="sendButton" type="submit" aria-label="Send message" title="Send">
                <svg viewBox="0 0 24 24"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>
                <span class="send-label">Send</span>
              </button>
            </form>
          </div>
        </div>
      </section>
    </main>
  </div>

  <dialog class="upload-dialog" id="uploadDialog">
    <form class="upload-form" id="uploadForm" method="dialog">
      <div class="upload-heading">
        <strong>Upload client document</strong>
        <button class="upload-close" id="uploadClose" type="button" aria-label="Close upload form">&times;</button>
      </div>
      <label>Client ID
        <input name="client_id" id="uploadClientId" type="text" maxlength="100" required>
      </label>
      <button class="download-all-button" id="downloadAllButton" type="button">Download All Documents</button>
      <label>Category
        <select name="category" id="uploadCategory" required>
          <option value="ITR">ITR</option>
          <option value="GST">GST</option>
          <option value="Other">Other</option>
        </select>
      </label>
      <label>Document
        <input name="file" id="uploadFile" type="file" accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png" multiple>
      </label>
      <div class="upload-help">PDF, JPG, JPEG or PNG. Maximum size 10 MB.</div>
      <div class="selected-files" id="selectedFiles" aria-label="Selected files"></div>
      <div class="upload-status" id="uploadStatus" role="status" aria-live="polite"></div>
      <button class="upload-submit" id="uploadSubmit" type="submit">Upload document</button>
    </form>
  </dialog>

  <script>
    /* =========================================================================
       1. DOM REFERENCES & STATE
       ========================================================================= */
    const messages = document.getElementById("messages");
    const input = document.getElementById("messageInput");
    const sendButton = document.getElementById("sendButton");
    const uploadButton = document.getElementById("uploadButton");
    const uploadDialog = document.getElementById("uploadDialog");
    const uploadClose = document.getElementById("uploadClose");
    const uploadForm = document.getElementById("uploadForm");
    const uploadStatus = document.getElementById("uploadStatus");
    const uploadSubmit = document.getElementById("uploadSubmit");
    const uploadFile = document.getElementById("uploadFile");
    const selectedFiles = document.getElementById("selectedFiles");
    const downloadAllButton = document.getElementById("downloadAllButton");
    const clientDocumentsClientId = document.getElementById("clientDocumentsClientId");
    const downloadZipMain = document.getElementById("downloadZipMain");
    const downloadZipArrow = document.getElementById("downloadZipArrow");
    const clientDocumentsMenu = document.getElementById("clientDocumentsMenu");
    const clientDocumentsStatus = document.getElementById("clientDocumentsStatus");
    const clientDocumentsPanel = document.getElementById("clientDocumentsPanel");
    const clientDocumentsPanelTitle = document.getElementById("clientDocumentsPanelTitle");
    const clientDocumentsPanelClose = document.getElementById("clientDocumentsPanelClose");
    const clientDocumentsResults = document.getElementById("clientDocumentsResults");
    const notice = document.getElementById("notice");
    const chatForm = document.getElementById("chatForm");
    const sidebar = document.getElementById("sidebar");
    const overlay = document.getElementById("mobileOverlay");
    const mobileMenu = document.getElementById("mobileMenu");
    const drawerClose = document.getElementById("drawerClose");
    const connectionBadge = document.getElementById("connectionBadge");
    const connectionText = document.getElementById("connectionText");

    const threadId = getOrCreateThreadId();
    let waitingForApproval = false;
    let uploadInProgress = false;
    let pendingUploadFiles = [];
    let clientDocumentsInProgress = false;
    let isSubmitting = false;
    let typingElement = null;

    if (window.marked) {
      marked.setOptions({ breaks: true, gfm: true });
    }

    if (window.DOMPurify && typeof window.DOMPurify.addHook === "function") {
      window.DOMPurify.addHook("afterSanitizeAttributes", (node) => {
        if (node.tagName === "A") {
          const href = node.getAttribute("href") || "";
          if (/^https?:/i.test(href)) {
            node.setAttribute("target", "_blank");
            node.setAttribute("rel", "noopener noreferrer");
          } else if (!/^mailto:/i.test(href)) {
            node.removeAttribute("href");
          }
        }
      });
    }

    const BOLD_KV_RE = /^\s*(?:[-*]\s*|\d+[.)]\s*)?\*\*([^*\n]+?)(?::\*\*|\*\*\s*:)\s*(.*?)\s*$/;
    const PLAIN_KV_RE = /^\s*(?:[-*]\s*|\d+[.)]\s*)?([A-Za-z][A-Za-z0-9\s/()#-]{1,30}):\s+(.*?)\s*$/;
    const STATUS_LINE_RE = /\*\*Status(?::\*\*|\*\*\s*:)\s*([^\n]+)/i;
    const LEADING_STATUS_RE = /^\s*\*\*Status(?::\*\*|\*\*\s*:)\s*[^\n]+\n?/im;

    const SECTION_ICONS = {
      client: '<svg viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/></svg>',
      document: '<svg viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/></svg>',
      missing: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg>',
      payment: '<svg viewBox="0 0 24 24"><rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20M6 15h4"/></svg>',
      followup: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>',
      default: '<svg viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/></svg>'
    };

    const TABLE_SCHEMAS = {
      filing: {
        headers: [
          "Requirement ID",
          "Document Name",
          "Filing Type",
          "Financial Year",
          "Status",
          "Submitted Document",
          "Upload Date",
          "Verification Status"
        ]
      },
      missing: {
        headers: [
          "Requirement ID",
          "Document Name",
          "Filing Type",
          "Financial Year",
          "Status"
        ]
      },
      submitted: {
        headers: [
          "Document Name",
          "File Name",
          "Upload Date",
          "Verification Status"
        ]
      },
      payment: {
        headers: [
          "Payment ID",
          "Amount",
          "Currency",
          "Due Date",
          "Paid Date",
          "Status"
        ]
      }
    };

    const FIELD_ALIASES = {
      "requirement id": "Requirement ID",
      "req id": "Requirement ID",
      "req": "Requirement ID",
      "document requirement id": "Requirement ID",
      "document name": "Document Name",
      "document": "Document Name",
      "doc name": "Document Name",
      "doc": "Document Name",
      "required document": "Document Name",
      "filing type": "Filing Type",
      "filing": "Filing Type",
      "type": "Filing Type",
      "return type": "Filing Type",
      "financial year": "Financial Year",
      "fy": "Financial Year",
      "assessment year": "Financial Year",
      "status": "Status",
      "requirement status": "Status",
      "document status": "Status",
      "payment status": "Status",
      "submitted document": "Submitted Document",
      "submitted doc": "Submitted Document",
      "file name": "File Name",
      "filename": "File Name",
      "file": "File Name",
      "uploaded file": "File Name",
      "upload date": "Upload Date",
      "uploaded": "Upload Date",
      "uploaded on": "Upload Date",
      "submitted date": "Upload Date",
      "submitted on": "Upload Date",
      "date uploaded": "Upload Date",
      "verification status": "Verification Status",
      "verification": "Verification Status",
      "verified status": "Verification Status",
      "payment id": "Payment ID",
      "pay id": "Payment ID",
      "id": "Payment ID",
      "transaction id": "Payment ID",
      "amount": "Amount",
      "fee": "Amount",
      "currency": "Currency",
      "due date": "Due Date",
      "due": "Due Date",
      "due on": "Due Date",
      "paid date": "Paid Date",
      "paid on": "Paid Date",
      "payment date": "Paid Date"
    };

    /* =========================================================================
       2. UTILITIES
       ========================================================================= */
    function getOrCreateThreadId() {
      const storageKey = "ca_agent_thread";
      try {
        const existing = sessionStorage.getItem(storageKey);
        if (existing) {
          return existing;
        }
      } catch {
        // Ignore storage restrictions
      }

      let id;
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        id = window.crypto.randomUUID();
      } else {
        id = "ca-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
      }

      try {
        sessionStorage.setItem(storageKey, id);
      } catch {
        // Ignore storage restrictions
      }

      return id;
    }

    function escapeHtml(value) {
      return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;"
      }[ch]));
    }

    function stripInlineMarkdown(value) {
      return String(value ?? "")
        .replace(/^\s*`+|`+\s*$/g, "")
        .replace(/\*\*([^*]+)\*\*/g, "$1")
        .replace(/__([^_]+)__/g, "$1")
        .replace(/\*([^*]+)\*/g, "$1")
        .trim();
    }

    function normalizeKey(rawKey) {
      return stripInlineMarkdown(rawKey)
        .toLowerCase()
        .replace(/[:_\-]+/g, " ")
        .replace(/\s+/g, " ")
        .trim();
    }

    function canonicalField(rawKey) {
      const norm = normalizeKey(rawKey);
      return FIELD_ALIASES[norm] || stripInlineMarkdown(rawKey).replace(/:$/, "").trim();
    }

    function formatTimeNow() {
      return new Date().toLocaleTimeString([], {
        hour: "numeric",
        minute: "2-digit"
      });
    }

    function isValidEmail(value) {
      return /^[^\s@<>"]+@[^\s@<>"]+\.[^\s@<>"]+$/.test(String(value || "").trim());
    }

    function scrollLatest() {
      requestAnimationFrame(() => {
        messages.scrollTop = messages.scrollHeight;
      });
    }

    function autoResizeInput() {
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 132) + "px";
    }

    function safeMarkdown(text) {
      const raw = String(text ?? "");
      if (window.marked && window.DOMPurify) {
        return window.DOMPurify.sanitize(window.marked.parse(raw), {
          FORBID_TAGS: ["script", "style", "iframe", "object", "embed", "form", "input"],
          FORBID_ATTR: ["onerror", "onload", "onclick", "onmouseover", "style"],
          ALLOW_DATA_ATTR: false
        });
      }
      return escapeHtml(raw).replace(/\n/g, "<br>");
    }

    /* =========================================================================
       3. STATUS BADGES & SECTION ICONS
       ========================================================================= */
    function getStatusClass(value) {
      const text = String(value || "").trim().toLowerCase();
      if (!text || text === "â€”" || text === "-" || text === "n/a" || text === "none") {
        return "neutral";
      }
      if (/fail|error|unsuccessful/.test(text)) {
        return "failed";
      }
      if (/reject|declin|overdue|cancel/.test(text)) {
        return "rejected";
      }
      if (/not\s+verified|unverified|not\s+submitted|pending|due|awaiting|missing|required|incomplete|partial|in\s+progress/.test(text)) {
        return "pending";
      }
      if (/verified/.test(text)) {
        return "verified";
      }
      if (/completed|complete|paid|approved|success|resolved/.test(text)) {
        return "completed";
      }
      if (/submitted|uploaded|received|sent|simulated/.test(text)) {
        return "submitted";
      }
      return "neutral";
    }

    function statusBadge(value) {
      const clean = stripInlineMarkdown(value);
      if (!clean || clean === "-" || clean === "â€”") {
        return "â€”";
      }
      const cls = getStatusClass(clean);
      return `<span class="badge ${cls}">${escapeHtml(clean)}</span>`;
    }

    function getSectionIcon(title) {
      const t = String(title || "").toLowerCase();
      if (/client|profile|account/.test(t)) return SECTION_ICONS.client;
      if (/missing|outstanding|pending doc/.test(t)) return SECTION_ICONS.missing;
      if (/payment|invoice|fee|billing/.test(t)) return SECTION_ICONS.payment;
      if (/follow|reminder|approval|action/.test(t)) return SECTION_ICONS.followup;
      if (/document|filing|requirement|submitted|upload/.test(t)) return SECTION_ICONS.document;
      return SECTION_ICONS.default;
    }

    function detectTableCategory(title) {
      const t = String(title || "").toLowerCase();
      if (/missing\s+document|outstanding\s+document|pending\s+document/.test(t)) return "missing";
      if (/submitted\s+document|uploaded\s+document|received\s+document/.test(t)) return "submitted";
      if (/filing\s+requirement|document\s+requirement|required\s+document/.test(t)) return "filing";
      if (/payment|billing|invoice/.test(t)) return "payment";
      return null;
    }

    /* =========================================================================
       4. MARKDOWN & STRUCTURED RESPONSE PARSER
       ========================================================================= */
    function parseSections(markdown) {
      const lines = String(markdown || "").replace(/\r/g, "").split("\n");
      const sections = [];
      let current = { title: "", lines: [] };
      let inCodeFence = false;

      for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        const trimmed = line.trim();

        if (/^```/.test(trimmed)) {
          inCodeFence = !inCodeFence;
          current.lines.push(line);
          continue;
        }

        if (!inCodeFence) {
          const headingMatch = line.match(/^#{1,4}\s+(.+?)\s*#*\s*$/);
          if (headingMatch) {
            if (current.title || current.lines.join("").trim()) {
              sections.push(current);
            }
            current = {
              title: stripInlineMarkdown(headingMatch[1]).replace(/:$/, "").trim(),
              lines: []
            };
            continue;
          }

          const boldHeadingMatch = trimmed.match(/^\*\*([^*\n]{2,60})\*\*:?\s*$/);
          if (boldHeadingMatch) {
            const candidate = boldHeadingMatch[1].replace(/:$/, "").trim();
            const prevBlank = i === 0 || !lines[i - 1].trim();
            const nextLine = (lines[i + 1] || "").trim();
            const looksLikeSection =
              prevBlank &&
              nextLine &&
              !/^[-*]\s+\*\*/.test(candidate) &&
              /(client|detail|filing|requirement|submitted|missing|payment|follow|approval|summary|document|record)/i.test(candidate);

            if (looksLikeSection) {
              if (current.title || current.lines.join("").trim()) {
                sections.push(current);
              }
              current = { title: candidate, lines: [] };
              continue;
            }
          }
        }

        current.lines.push(line);
      }

      if (current.title || current.lines.join("").trim()) {
        sections.push(current);
      }

      return sections;
    }

    function splitTableCells(line) {
      let trimmed = line.trim();
      if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
      if (trimmed.endsWith("|") && !trimmed.endsWith("\\|")) trimmed = trimmed.slice(0, -1);

      const cells = [];
      let buffer = "";
      for (let i = 0; i < trimmed.length; i++) {
        if (trimmed[i] === "\\" && trimmed[i + 1] === "|") {
          buffer += "|";
          i++;
        } else if (trimmed[i] === "|") {
          cells.push(buffer.trim());
          buffer = "";
        } else {
          buffer += trimmed[i];
        }
      }
      cells.push(buffer.trim());
      return cells;
    }

    function isTableSeparatorLine(line) {
      const trimmed = line.trim();
      if (!trimmed.includes("|") && !/^:?-{3,}:?$/.test(trimmed)) {
        return false;
      }
      const cells = splitTableCells(trimmed);
      return cells.length >= 2 && cells.every((cell) => /^:?-{2,}:?$/.test(cell));
    }

    function splitIntoBlocks(lines) {
      const blocks = [];
      let i = 0;
      let proseBuffer = [];

      const flushProse = () => {
        if (proseBuffer.length && proseBuffer.some((l) => l.trim())) {
          blocks.push({ type: "prose", lines: proseBuffer });
        }
        proseBuffer = [];
      };

      while (i < lines.length) {
        const line = lines[i];
        const trimmed = line.trim();

        if (/^```/.test(trimmed)) {
          flushProse();
          const codeLines = [line];
          i++;
          while (i < lines.length) {
            codeLines.push(lines[i]);
            if (/^```/.test(lines[i].trim())) {
              i++;
              break;
            }
            i++;
          }
          blocks.push({ type: "code", lines: codeLines });
          continue;
        }

        if (
          trimmed.includes("|") &&
          i + 1 < lines.length &&
          isTableSeparatorLine(lines[i + 1])
        ) {
          flushProse();
          const tableLines = [line, lines[i + 1]];
          i += 2;
          while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim() !== "") {
            tableLines.push(lines[i]);
            i++;
          }
          blocks.push({ type: "table", lines: tableLines });
          continue;
        }

        proseBuffer.push(line);
        i++;
      }

      flushProse();
      return blocks;
    }

    function parseMarkdownTableBlock(tableLines) {
      if (tableLines.length < 2) {
        return null;
      }

      const headers = splitTableCells(tableLines[0]).map((h) => stripInlineMarkdown(h));
      const separators = splitTableCells(tableLines[1]);
      const alignments = headers.map((_, idx) => {
        const sep = separators[idx] || "";
        if (sep.startsWith(":") && sep.endsWith(":")) return "center";
        if (sep.endsWith(":")) return "right";
        return "left";
      });

      const bodyRows = tableLines
        .slice(2)
        .filter((line) => line.trim() && !isTableSeparatorLine(line))
        .map((line) => {
          const cells = splitTableCells(line);
          return headers.map((_, idx) => (cells[idx] !== undefined && cells[idx] !== "" ? cells[idx] : "â€”"));
        });

      if (!headers.length || !bodyRows.length) {
        return null;
      }

      return { headers, rows: bodyRows, alignments };
    }

    function parseAmountAndCurrency(rawAmount, rawCurrency) {
      const amtText = stripInlineMarkdown(rawAmount || "").trim();
      const curText = stripInlineMarkdown(rawCurrency || "").trim();

      if (!amtText || amtText === "â€”") {
        return { amount: "â€”", currency: curText || "â€”" };
      }

      if (curText && curText !== "â€”") {
        return {
          amount: amtText.replace(/^(INR|USD|EUR|GBP|AED|SGD)\s+/i, "").trim() || amtText,
          currency: curText
        };
      }

      const codePrefix = amtText.match(/^(INR|USD|EUR|GBP|AED|SGD)\s+([0-9][0-9,]*(?:\.\d{1,2})?)$/i);
      if (codePrefix) {
        return { amount: codePrefix[2], currency: codePrefix[1].toUpperCase() };
      }

      const codeSuffix = amtText.match(/^([0-9][0-9,]*(?:\.\d{1,2})?)\s+(INR|USD|EUR|GBP|AED|SGD)$/i);
      if (codeSuffix) {
        return { amount: codeSuffix[1], currency: codeSuffix[2].toUpperCase() };
      }

      const symbolMatch = amtText.match(/^([â‚¹$â‚¬Â£])\s*([0-9][0-9,]*(?:\.\d{1,2})?)$/);
      if (symbolMatch) {
        const symbolMap = { "â‚¹": "INR", "$": "USD", "â‚¬": "EUR", "Â£": "GBP" };
        return { amount: symbolMatch[2], currency: symbolMap[symbolMatch[1]] || "â€”" };
      }

      return { amount: amtText, currency: "â€”" };
    }

    function extractPairs(lines) {
      const pairs = [];
      const leftovers = [];

      for (const line of lines) {
        if (!line.trim()) continue;

        const match = line.match(BOLD_KV_RE) || line.match(PLAIN_KV_RE);
        if (match && match[2].trim() && !/^https?$/i.test(match[1].trim())) {
          pairs.push([
            stripInlineMarkdown(match[1]).replace(/:$/, "").trim(),
            match[2].trim()
          ]);
          continue;
        }

        leftovers.push(line);
      }

      return { pairs, leftovers };
    }

    function parseKeyValueRecords(lines, category) {
      const records = [];
      let current = {};
      const notes = [];

      const flush = () => {
        if (Object.keys(current).length > 0) {
          records.push(current);
          current = {};
        }
      };

      for (const rawLine of lines) {
        const trimmed = rawLine.trim();

        if (!trimmed || /^---+$|^\*\*\*+$/.test(trimmed)) {
          flush();
          continue;
        }

        const match = rawLine.match(BOLD_KV_RE) || rawLine.match(PLAIN_KV_RE);
        if (match && !/^https?$/i.test(match[1].trim())) {
          const field = canonicalField(match[1]);
          const value = stripInlineMarkdown(match[2]).trim();

          if (
            Object.prototype.hasOwnProperty.call(current, field) ||
            ((field === "Payment ID" || field === "Requirement ID") && Object.keys(current).length > 0)
          ) {
            flush();
          }

          current[field] = value;
          continue;
        }

        if (Object.keys(current).length === 0) {
          notes.push(rawLine);
        }
      }

      flush();

      const valid = records.filter((rec) => Object.keys(rec).length >= 2);
      if (!valid.length) {
        return null;
      }

      return { records: valid, notes };
    }

    function parseNestedBulletRecords(lines, category) {
      const records = [];
      let current = null;
      const notes = [];

      for (const rawLine of lines) {
        const trimmed = rawLine.trim();
        if (!trimmed) continue;

        const isIndented = /^\s{2,}[-*]\s+/.test(rawLine);
        const isTopBullet = /^(?:[-*]|\d+[.)])\s+/.test(trimmed) && !isIndented;

        if (isTopBullet) {
          const kvCheck = trimmed.match(BOLD_KV_RE);
          if (kvCheck && FIELD_ALIASES[normalizeKey(kvCheck[1])]) {
            return null;
          }

          if (current) records.push(current);
          current = parseSingleBulletToRecord(trimmed, category) || { _raw: trimmed };
          continue;
        }

        if (isIndented && current) {
          const subMatch = trimmed.match(BOLD_KV_RE) || trimmed.match(/^[-*]\s+([^:*\n]+?)\s*:\s*(.+)$/);
          if (subMatch) {
            const field = canonicalField(subMatch[1]);
            current[field] = stripInlineMarkdown(subMatch[2]);
          }
          continue;
        }

        if (!current) {
          notes.push(rawLine);
        }
      }

      if (current) records.push(current);

      const valid = records.filter((r) => {
        const keys = Object.keys(r).filter((k) => k !== "_raw");
        return keys.length >= 2;
      });

      if (!valid.length) {
        return null;
      }

      return { records: valid, notes };
    }

    function parseSingleBulletToRecord(line, category) {
      const cleaned = line.trim().replace(/^(?:[-*]|\d+[.)])\s+/, "").trim();
      if (!cleaned) return null;

      if (cleaned.includes(" | ")) {
        const parts = cleaned.split(/\s*\|\s*/);
        const rec = {};
        for (const part of parts) {
          const kv = part.match(/^\*\*([^*]+?)(?::\*\*|\*\*\s*:)\s*(.*)$/) || part.match(/^([^:*]+?)\s*:\s*(.+)$/);
          if (kv) {
            rec[canonicalField(kv[1])] = stripInlineMarkdown(kv[2]);
          }
        }
        if (Object.keys(rec).length >= 2) {
          return rec;
        }
      }

      if (category === "filing" || category === "missing") {
        const rec = {};
        const reqMatch = cleaned.match(/\b(REQ[-_\s]?\d+[A-Z0-9-]*)\b/i);
        if (reqMatch) rec["Requirement ID"] = reqMatch[1].toUpperCase();

        const parenMatch = cleaned.match(/\*\*([^*]+)\*\*\s*\(([^,)]+),\s*(?:FY\s*)?([^)]+)\)(?:\s*(?:[-â€“â€”:]\s*)(.*))?/i);
        if (parenMatch) {
          rec["Document Name"] = parenMatch[1].trim();
          rec["Filing Type"] = parenMatch[2].trim();
          rec["Financial Year"] = parenMatch[3].replace(/^FY\s*/i, "").trim();

          const rest = (parenMatch[4] || "").trim();
          if (rest) {
            const statusField = rest.match(/status\s*:\s*([^|,;]+)/i);
            const verField = rest.match(/verification(?:\s+status)?\s*:\s*([^|,;]+)/i);
            const dateField = rest.match(/\b(\d{4}-\d{2}-\d{2})\b/);
            const fileField = rest.match(/`([^`]+)`/);
            if (statusField) rec["Status"] = stripInlineMarkdown(statusField[1]);
            else if (!verField && !dateField && !fileField) {
              const cleanedRest = stripInlineMarkdown(rest).replace(/^status\s*:\s*/i, "").trim();
              if (cleanedRest) rec["Status"] = cleanedRest;
            }
            if (verField) rec["Verification Status"] = stripInlineMarkdown(verField[1]);
            if (dateField) rec["Upload Date"] = dateField[1];
            if (fileField) rec["Submitted Document"] = fileField[1];
          }
          return rec;
        }

        const nameMatch = cleaned.match(/\*\*([^*]+)\*\*/);
        if (nameMatch && reqMatch) {
          rec["Document Name"] = nameMatch[1].trim();
          return rec;
        }
        return null;
      }

      if (category === "submitted") {
        const rec = {};
        const nameMatch = cleaned.match(/\*\*([^*]+)\*\*/);
        const fileMatch = cleaned.match(/`([^`]+)`/);
        const dateMatch = cleaned.match(/\b(\d{4}-\d{2}-\d{2})\b/);
        const verMatch = cleaned.match(/\b(Not Verified|Unverified|Verified|Submitted|Uploaded|Pending|Rejected|Approved|Failed)\b/i);

        if (!nameMatch && !fileMatch) return null;
        if (nameMatch) rec["Document Name"] = nameMatch[1].trim();
        if (fileMatch) rec["File Name"] = fileMatch[1].trim();
        if (dateMatch) rec["Upload Date"] = dateMatch[1];
        if (verMatch) rec["Verification Status"] = verMatch[1];
        return Object.keys(rec).length >= 2 ? rec : null;
      }

      if (category === "payment") {
        const rec = {};
        const idMatch = cleaned.match(/\b(PAY[-_\s]?\d+[A-Z0-9-]*)\b/i);
        if (idMatch) rec["Payment ID"] = idMatch[1].toUpperCase();

        const amtMatch = cleaned.match(/(?:INR|USD|EUR|GBP|â‚¹|\$|â‚¬|Â£)\s*[0-9][0-9,]*(?:\.\d{1,2})?/i);
        if (amtMatch) {
          const parsedAmt = parseAmountAndCurrency(amtMatch[0], "");
          rec["Amount"] = parsedAmt.amount;
          rec["Currency"] = parsedAmt.currency;
        }

        const dueMatch = cleaned.match(/due(?:\s+date)?\s*:\s*(\d{4}-\d{2}-\d{2})/i);
        const paidMatch = cleaned.match(/paid(?:\s+date)?\s*:\s*(\d{4}-\d{2}-\d{2})/i);
        const statusMatch = cleaned.match(/\b(Paid|Pending|Overdue|Completed|Failed|Rejected)\b/i);

        if (dueMatch) rec["Due Date"] = dueMatch[1];
        if (paidMatch) rec["Paid Date"] = paidMatch[1];
        if (statusMatch) rec["Status"] = statusMatch[1];

        return Object.keys(rec).length >= 2 ? rec : null;
      }

      return null;
    }

    function mapRecordsToSchema(records, category) {
      const schema = TABLE_SCHEMAS[category];
      if (!schema) return null;

      const rows = records.map((rec) => {
        if (category === "payment") {
          const { amount, currency } = parseAmountAndCurrency(rec["Amount"], rec["Currency"]);
          return [
            rec["Payment ID"] || "â€”",
            amount,
            currency,
            rec["Due Date"] || "â€”",
            rec["Paid Date"] || "â€”",
            rec["Status"] || "â€”"
          ];
        }

        if (category === "filing") {
          return [
            rec["Requirement ID"] || "â€”",
            rec["Document Name"] || "â€”",
            rec["Filing Type"] || "â€”",
            rec["Financial Year"] || "â€”",
            rec["Status"] || "â€”",
            rec["Submitted Document"] || rec["File Name"] || "â€”",
            rec["Upload Date"] || "â€”",
            rec["Verification Status"] || "â€”"
          ];
        }

        if (category === "missing") {
          return [
            rec["Requirement ID"] || "â€”",
            rec["Document Name"] || "â€”",
            rec["Filing Type"] || "â€”",
            rec["Financial Year"] || "â€”",
            rec["Status"] || "â€”"
          ];
        }

        if (category === "submitted") {
          return [
            rec["Document Name"] || "â€”",
            rec["File Name"] || rec["Submitted Document"] || "â€”",
            rec["Upload Date"] || "â€”",
            rec["Verification Status"] || rec["Status"] || "â€”"
          ];
        }

        return schema.headers.map((h) => rec[h] || "â€”");
      });

      return { headers: schema.headers, rows };
    }

    function parseStructuredRows(title, lines) {
      const category = detectTableCategory(title);
      if (!category) return null;

      const nested = parseNestedBulletRecords(lines, category);
      if (nested) {
        const mapped = mapRecordsToSchema(nested.records, category);
        if (mapped) return { ...mapped, notes: nested.notes };
      }

      const kv = parseKeyValueRecords(lines, category);
      if (kv) {
        const mapped = mapRecordsToSchema(kv.records, category);
        if (mapped) return { ...mapped, notes: kv.notes };
      }

      const bulletRecords = [];
      const notes = [];
      for (const rawLine of lines) {
        const trimmed = rawLine.trim();
        if (!trimmed) continue;
        if (/^(?:[-*]|\d+[.)])\s+/.test(trimmed)) {
          const rec = parseSingleBulletToRecord(trimmed, category);
          if (rec) bulletRecords.push(rec);
          else notes.push(rawLine);
        } else {
          notes.push(rawLine);
        }
      }

      if (bulletRecords.length) {
        const mapped = mapRecordsToSchema(bulletRecords, category);
        if (mapped) return { ...mapped, notes };
      }

      return null;
    }

    /* =========================================================================
       5. TABLE, DETAIL & SECTION RENDERERS
       ========================================================================= */
    function getTableWidthClass(columnCount) {
      if (columnCount >= 7) return "cols-wide";
      if (columnCount >= 6) return "cols-6";
      if (columnCount >= 5) return "cols-5";
      return "cols-4";
    }

function renderCellContent(header, rawValue, alignment) {
  const value = stripInlineMarkdown(rawValue);
  const headerLower = String(header || "").toLowerCase();

  const isEmpty =
    !value ||
    value === "â€”" ||
    value === "-" ||
    value.toLowerCase() === "null" ||
    value.toLowerCase() === "none" ||
    value.toLowerCase() === "n/a";

  if (isEmpty) {
    let label = "Not available";

    if (/submitted\s*document|uploaded\s*document|file\s*name/.test(headerLower)) {
      label = "Not submitted";
    } else if (/verification\s*status/.test(headerLower)) {
      label = "Not verified";
    } else if (/requirement\s*id|document\s*id/.test(headerLower)) {
      label = "Not assigned";
    } else if (/status/.test(headerLower)) {
      label = "Not available";
    }

    return `<td class="cell-nowrap"><span class="missing-value">${label}</span></td>`;
  }

  if (/status/.test(headerLower) && !/notes|reason|comment/.test(headerLower) && value.length <= 32) {
    return `<td class="cell-nowrap">${statusBadge(value)}</td>`;
  }

  if (/^(?:requirement|payment|client|thread|transaction|doc(?:ument)?)\s*id$|^id$/.test(headerLower)) {
    return `<td class="cell-id">${escapeHtml(value)}</td>`;
  }

  if (/amount|fee|total|balance/.test(headerLower) || alignment === "right") {
    return `<td class="cell-num">${escapeHtml(value)}</td>`;
  }

  if (/file\s*name|submitted\s*doc/.test(headerLower) && value.includes(".")) {
    return `<td class="cell-nowrap"><span class="cell-code" title="${escapeHtml(value)}">${escapeHtml(value)}</span></td>`;
  }

  if (/date|year|fy|currency|filing\s*type/.test(headerLower)) {
    return `<td class="cell-nowrap">${escapeHtml(value)}</td>`;
  }

  if (/name|description|note|message|reason/.test(headerLower)) {
    return `<td class="cell-wrap">${escapeHtml(value)}</td>`;
  }

  return `<td class="cell-nowrap">${escapeHtml(value)}</td>`;
}


    function renderDataTable(headers, rows, alignments = []) {
      const widthClass = getTableWidthClass(headers.length);
      const headHtml = headers
        .map((header, idx) => {
          const isNumeric = /amount|fee|total|balance/i.test(header) || alignments[idx] === "right";
          return `<th scope="col"${isNumeric ? ' class="col-right"' : ""}>${escapeHtml(header)}</th>`;
        })
        .join("");

      const bodyHtml = rows
        .map((row) => {
          const cells = headers
            .map((header, idx) => renderCellContent(header, row[idx] ?? "â€”", alignments[idx] || "left"))
            .join("");
          return `<tr>${cells}</tr>`;
        })
        .join("");

      return `
        <div class="data-table-wrap">
          <table class="data-table ${widthClass}">
            <thead><tr>${headHtml}</tr></thead>
            <tbody>${bodyHtml}</tbody>
          </table>
        </div>
      `;
    }

    function renderDetailList(pairs) {
      return `
        <dl class="detail-list">
          ${pairs.map(([key, rawVal]) => {
            const cleanVal = stripInlineMarkdown(rawVal);
            let valueHtml;

            if (/email/i.test(key) && isValidEmail(cleanVal)) {
              const safeEmail = escapeHtml(cleanVal);
              valueHtml = `<a href="mailto:${safeEmail}">${safeEmail}</a>`;
            } else if (/status/i.test(key) && cleanVal.length <= 32) {
              valueHtml = statusBadge(cleanVal);
            } else {
              valueHtml = escapeHtml(cleanVal || "â€”");
            }

            return `
              <div class="detail-row">
                <dt>${escapeHtml(key)}</dt>
                <dd>${valueHtml}</dd>
              </div>
            `;
          }).join("")}
        </dl>
      `;
    }

    function renderMixedBlocks(lines) {
      const blocks = splitIntoBlocks(lines);
      let hasTable = false;

      const htmlParts = blocks.map((block) => {
        if (block.type === "table") {
          const parsed = parseMarkdownTableBlock(block.lines);
          if (parsed) {
            hasTable = true;
            return renderDataTable(parsed.headers, parsed.rows, parsed.alignments);
          }
        }
        return `<div class="plain-response">${safeMarkdown(block.lines.join("\n"))}</div>`;
      });

      return {
        html: `<div class="card-section-stack">${htmlParts.join("")}</div>`,
        hasTable
      };
    }

    function renderSection(section) {
      const title = section.title || "Details";
      const blocks = splitIntoBlocks(section.lines);
      const hasMarkdownTable = blocks.some((b) => b.type === "table");
      let bodyHtml = "";
      let fullWidth = false;

      if (hasMarkdownTable) {
        const rendered = renderMixedBlocks(section.lines);
        bodyHtml = rendered.html;
        fullWidth = rendered.hasTable;
      } else {
        const structured = parseStructuredRows(title, section.lines);
        if (structured && structured.rows.length) {
          const parts = [];
          if (structured.notes && structured.notes.some((l) => l.trim())) {
            parts.push(`<div class="plain-response">${safeMarkdown(structured.notes.join("\n"))}</div>`);
          }
          parts.push(renderDataTable(structured.headers, structured.rows));
          bodyHtml = `<div class="card-section-stack">${parts.join("")}</div>`;
          fullWidth = true;
        } else {
          const { pairs, leftovers } = extractPairs(section.lines);
          if (pairs.length >= 2) {
            const parts = [];
            if (leftovers.some((l) => l.trim())) {
              parts.push(`<div class="plain-response">${safeMarkdown(leftovers.join("\n"))}</div>`);
            }
            parts.push(renderDetailList(pairs));
            bodyHtml = `<div class="card-section-stack">${parts.join("")}</div>`;
            fullWidth = /follow|approval|message/i.test(title) && pairs.some(([k]) => /message|body|content/i.test(k));
          } else {
            bodyHtml = `<div class="plain-response">${safeMarkdown(section.lines.join("\n"))}</div>`;
          }
        }
      }

      return `
        <section class="response-card${fullWidth ? " full" : ""}">
          <h3 class="card-title">
            <span class="card-title-icon" aria-hidden="true">${getSectionIcon(title)}</span>
            <span>${escapeHtml(title)}</span>
          </h3>
          ${bodyHtml}
        </section>
      `;
    }

    function renderAssistant(text) {
      const cleaned = String(text || "").replace(LEADING_STATUS_RE, "");
      const sections = parseSections(cleaned);

      if (sections.length > 1 || (sections.length === 1 && sections[0].title)) {
        return `<div class="response-grid">${sections.map(renderSection).join("")}</div>`;
      }

      const rendered = renderMixedBlocks(cleaned.split("\n"));
      return rendered.html;
    }

    /* =========================================================================
       6. MESSAGE & TYPING INDICATOR UI
       ========================================================================= */
    function resolveMessageStatus(text, overrideStatus, requiresApproval) {
      if (requiresApproval || overrideStatus === "pending") {
        return { cls: "pending", label: "Approval required" };
      }
      if (overrideStatus === "error") {
        return { cls: "error", label: "Error" };
      }

      const match = String(text || "").match(STATUS_LINE_RE);
      if (match) {
        const label = stripInlineMarkdown(match[1]);
        const cls = getStatusClass(label);
        if (cls === "pending") return { cls: "pending", label };
        if (cls === "rejected" || cls === "failed") return { cls: "error", label };
        return { cls: "success", label };
      }

      return { cls: "success", label: "Success" };
    }

    function initialsForName(name) {
      const words = String(name || "")
        .trim()
        .split(/\s+/)
        .filter(Boolean);
      if (!words.length) return "CA";
      if (words.length === 1) {
        return words[0].slice(0, 2).toUpperCase();
      }
      return (words[0][0] + words[1][0]).toUpperCase();
    }

    function addMessage(text, type, options = {}) {
      const row = document.createElement("div");
      row.className = "message-row" + (type === "user" ? " user" : "");

      if (type === "user") {
        const wrap = document.createElement("div");
        wrap.className = "user-wrap";

        const line = document.createElement("div");
        line.className = "user-line";

        const bubble = document.createElement("div");
        bubble.className = "user-bubble";
        bubble.textContent = String(text ?? "");

        const avatar = document.createElement("div");
        avatar.className = "user-avatar";
        avatar.setAttribute("aria-hidden", "true");
        avatar.textContent = initialsForName(
          document.getElementById("profileName").textContent
        );

        const meta = document.createElement("div");
        meta.className = "message-meta user-meta";
        meta.textContent = formatTimeNow();

        line.append(bubble, avatar);
        wrap.append(line, meta);
        row.append(wrap);
      } else {
        const avatar = document.createElement("img");
        avatar.className = "assistant-avatar";
        avatar.setAttribute("aria-hidden", "true");
        avatar.src = "/static/ai-assistant-icon.png";
        avatar.alt = "CA Desk AI Assistant";

        const wrap = document.createElement("div");
        wrap.className = "assistant-wrap";

        const meta = document.createElement("div");
        meta.className = "message-meta";

        const name = document.createElement("strong");
        name.textContent = "CA Desk Assistant";

        const time = document.createElement("span");
        time.textContent = formatTimeNow();

        const statusInfo = resolveMessageStatus(
          text,
          options.status,
          Boolean(options.requiresApproval)
        );
        const statusEl = document.createElement("span");
        statusEl.className = "status-chip " + statusInfo.cls;
        statusEl.textContent = statusInfo.label;

        meta.append(name, time, statusEl);

        const bubble = document.createElement("div");
        bubble.className = "bubble";
        bubble.innerHTML = renderAssistant(text);

        wrap.append(meta, bubble);
        row.append(avatar, wrap);
      }

      messages.appendChild(row);
      scrollLatest();
      return row;
    }

    function showTyping() {
      removeTyping();
      typingElement = document.createElement("div");
      typingElement.className = "message-row";
      typingElement.innerHTML = `
        <img class="assistant-avatar" src="/static/ai-assistant-icon.png" alt="CA Desk AI Assistant">
        <div class="assistant-wrap">
          <div class="message-meta">
            <strong>CA Desk Assistant</strong>
            <span>Working...</span>
          </div>
          <div class="bubble">
            <span class="typing" aria-label="Processing request">
              <span></span><span></span><span></span>
            </span>
          </div>
        </div>
      `;
      messages.appendChild(typingElement);
      scrollLatest();
    }

    function removeTyping() {
      if (typingElement) {
        typingElement.remove();
        typingElement = null;
      }
    }

    function setBusy(busy) {
      sendButton.disabled = busy;
      input.disabled = busy;
    }

    /* =========================================================================
       7. API COMMUNICATION & HEALTH CHECK
       ========================================================================= */
    async function checkHealth() {
      try {
        const response = await fetch("/health", { cache: "no-store" });
        const data = await response.json();
        if (response.ok && data && data.ok) {
          connectionBadge.className = "connection";
          connectionText.textContent = "Agent Connected";
          return;
        }
      } catch {
        // Fall through to offline state
      }
      connectionBadge.className = "connection offline";
      connectionText.textContent = "Disconnected";
    }

    function extractErrorDetail(data, status) {
      if (data && typeof data.detail === "string") {
        return data.detail;
      }
      if (data && Array.isArray(data.detail)) {
        const joined = data.detail
          .map((item) => (item && item.msg ? item.msg : JSON.stringify(item)))
          .join("; ");
        if (joined) return joined;
      }
      return `Request failed (${status})`;
    }

    async function readResponse(response) {
      const raw = await response.text();
      let data;

      try {
        data = JSON.parse(raw);
      } catch {
        throw new Error(
          response.ok
            ? "The server returned an invalid response."
            : `Server error (${response.status}). Check backend logs.`
        );
      }

      if (!response.ok) {
        throw new Error(extractErrorDetail(data, response.status));
      }

      return data;
    }

    function getCsrfToken() {
      const match = document.cookie
        .split("; ")
        .find((item) => item.startsWith("ca_csrf="));
      return match ? decodeURIComponent(match.split("=")[1]) : "";
    }

    async function sendMessage(messageOverride = null) {
      const message = (messageOverride ?? input.value).trim();

      if (!message || waitingForApproval || isSubmitting) {
        return;
      }

      isSubmitting = true;
      addMessage(message, "user");
      input.value = "";
      autoResizeInput();
      setBusy(true);
      notice.textContent = "Processing request...";
      showTyping();

      try {
        const response = await fetch("/chat", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": getCsrfToken()
          },
          body: JSON.stringify({
            thread_id: threadId,
            message
          })
        });

        const result = await readResponse(response);
        removeTyping();

        addMessage(
          result.reply || result.message || "No response was returned.",
          "agent",
          {
            status: result.status,
            requiresApproval: Boolean(result.requires_approval && result.pending_action)
          }
        );

        if (result.requires_approval && result.pending_action) {
          showApproval(result.pending_action);
        }
      } catch (error) {
        removeTyping();
        addMessage(
          "I could not complete that request. " + error.message,
          "agent",
          { status: "error" }
        );
      } finally {
        isSubmitting = false;
        notice.textContent = "";
        setBusy(waitingForApproval);
        if (!waitingForApproval) {
          input.focus();
        }
      }
    }

    /* =========================================================================
       8. HUMAN APPROVAL WORKFLOW
       ========================================================================= */
    function formatActionValue(value) {
      if (typeof value === "string") return value;
      try {
        return JSON.stringify(value, null, 2);
      } catch {
        return String(value);
      }
    }

    function buildApprovalRows(action) {
      const args = action && typeof action.args === "object" && action.args !== null
        ? action.args
        : {};
      const source = { ...args, ...action };
      const rows = [];

      const actionName = source.name || source.tool || source.type || "Requested action";
      rows.push(["Action", formatActionValue(actionName)]);

      const recipient = source.to || source.recipient || source.email || source.client_email;
      if (recipient) {
        rows.push(["Recipient", formatActionValue(recipient)]);
      }

      const proposedMessage = source.text || source.message || source.body || source.content;
      if (proposedMessage) {
        rows.push(["Proposed Message", formatActionValue(proposedMessage)]);
      }

      const subject = source.subject;
      if (subject) {
        rows.push(["Subject", formatActionValue(subject)]);
      }

      const excludedKeys = new Set([
        "id", "name", "tool", "type", "args",
        "to", "recipient", "email", "client_email",
        "text", "message", "body", "content", "subject"
      ]);

      Object.entries(source).forEach(([key, value]) => {
        if (excludedKeys.has(key) || value === undefined || value === null || value === "") {
          return;
        }
        rows.push([canonicalField(key), formatActionValue(value)]);
      });

      if (action && action.id) {
        rows.push(["Action ID", formatActionValue(action.id)]);
      }

      return rows;
    }

    function showApproval(action) {
      waitingForApproval = true;
      setBusy(true);

      const card = document.createElement("section");
      card.className = "approval-card";
      card.setAttribute("aria-label", "Action approval required");

      const detailPairs = buildApprovalRows(action);
      card.innerHTML = `
        <div class="approval-header">
          <div class="approval-heading">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 9v4M12 17h.01"/><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/></svg>
            <span>Approval Required</span>
          </div>
          <span class="badge pending">Pending review</span>
        </div>
        <p class="approval-copy">
          Review the recipient and proposed message below. This action will not run until you explicitly approve it.
        </p>
        <div class="approval-details">
          ${renderDetailList(detailPairs)}
        </div>
        <p class="approval-note">
          Note: Approving executes the configured tool workflow. If a tool runs in demo mode, the message is simulated and not externally sent.
        </p>
        <div class="approval-actions">
          <button class="btn-approve" type="button">Approve action</button>
          <button class="btn-reject" type="button">Reject</button>
        </div>
      `;

      const approveBtn = card.querySelector(".btn-approve");
      const rejectBtn = card.querySelector(".btn-reject");

      approveBtn.addEventListener("click", () => decideApproval(true, card));
      rejectBtn.addEventListener("click", () => decideApproval(false, card));

      messages.appendChild(card);
      scrollLatest();
    }

    function markApprovalResolved(card, approved) {
      card.classList.add("resolved");
      if (!approved) {
        card.classList.add("rejected");
      }

      const headingSpan = card.querySelector(".approval-heading span");
      if (headingSpan) {
        headingSpan.textContent = approved ? "Approved by user" : "Rejected by user";
      }

      const badge = card.querySelector(".approval-header .badge");
      if (badge) {
        badge.className = "badge " + (approved ? "completed" : "rejected");
        badge.textContent = approved ? "Approved" : "Rejected";
      }

      const actionsEl = card.querySelector(".approval-actions");
      if (actionsEl) {
        actionsEl.remove();
      }
    }

    async function decideApproval(approve, card) {
      const buttons = card.querySelectorAll("button");
      buttons.forEach((btn) => {
        btn.disabled = true;
      });

      notice.textContent = approve ? "Processing approval..." : "Recording rejection...";
      showTyping();

      try {
        const response = await fetch("/approve", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": getCsrfToken()
          },
          body: JSON.stringify({
            thread_id: threadId,
            approve
          })
        });

        const result = await readResponse(response);
        removeTyping();
        markApprovalResolved(card, approve);

        addMessage(
          approve ? "Approved the requested action." : "Rejected the requested action.",
          "user"
        );

        if (result.reply || result.message) {
          addMessage(
            result.reply || result.message,
            "agent",
            {
              status: approve ? result.status : "success",
              requiresApproval: Boolean(result.requires_approval && result.pending_action)
            }
          );
        }

        if (result.requires_approval && result.pending_action) {
          showApproval(result.pending_action);
          return;
        }

        waitingForApproval = false;
        setBusy(false);
        input.focus();
      } catch (error) {
        removeTyping();
        addMessage(
          "The approval request could not be completed. " + error.message,
          "agent",
          { status: "error" }
        );
        buttons.forEach((btn) => {
          btn.disabled = false;
        });
      } finally {
        notice.textContent = "";
      }
    }

    /* =========================================================================
       9. NAVIGATION & EVENT LISTENERS
       ========================================================================= */
    function openMenu() {
      sidebar.classList.add("open");
      overlay.classList.add("show");
      mobileMenu.setAttribute("aria-expanded", "true");
    }

    function closeMenu() {
      sidebar.classList.remove("open");
      overlay.classList.remove("show");
      mobileMenu.setAttribute("aria-expanded", "false");
    }

    function validateClientDocumentId() {
      const clientId = clientDocumentsClientId.value.trim().toUpperCase();
      if (!/^C\d{4}$/.test(clientId)) {
        clientDocumentsStatus.textContent =
          "Enter a valid Client ID such as C0001.";
        clientDocumentsClientId.focus();
        return null;
      }
      clientDocumentsClientId.value = clientId;
      return clientId;
    }

    function setClientDocumentsBusy(busy, label) {
      clientDocumentsInProgress = busy;
      downloadZipMain.disabled = busy;
      downloadZipArrow.disabled = busy;
      downloadZipMain.querySelector("span").textContent =
        busy ? label : "Download ZIP";
      if (busy) clientDocumentsStatus.textContent = label + "...";
    }

    function closeClientDocumentsMenu() {
      clientDocumentsMenu.hidden = true;
      downloadZipArrow.setAttribute("aria-expanded", "false");
    }

    async function downloadAllClientDocuments() {
      if (clientDocumentsInProgress) return;
      const clientId = validateClientDocumentId();
      if (!clientId) return;
      setClientDocumentsBusy(true, "Preparing ZIP");
      closeClientDocumentsMenu();
      try {
        const response = await fetch(
          "/api/documents/client/" +
          encodeURIComponent(clientId) +
          "/download-all"
        );
        if (!response.ok) {
          const data = await response.json();
          throw new Error(extractErrorDetail(data, response.status));
        }
        const blob = await response.blob();
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = clientId + "_Documents.zip";
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(url);
        clientDocumentsStatus.textContent =
          "ZIP download prepared for " + clientId + ".";
      } catch (error) {
        clientDocumentsStatus.textContent = error.message;
      } finally {
        setClientDocumentsBusy(false, "");
      }
    }

    async function viewClientDocuments() {
      if (clientDocumentsInProgress) return;
      const clientId = validateClientDocumentId();
      if (!clientId) return;
      setClientDocumentsBusy(true, "Loading documents");
      closeClientDocumentsMenu();
      clientDocumentsPanel.hidden = false;
      clientDocumentsPanelTitle.textContent =
        "Uploaded documents — " + clientId;
      clientDocumentsResults.textContent = "Loading...";
      try {
        const response = await fetch(
          "/api/documents?client_id=" +
          encodeURIComponent(clientId)
        );
        const data = await response.json();
        if (!response.ok) {
          throw new Error(extractErrorDetail(data, response.status));
        }
        const rows = data.documents || [];
        if (!rows.length) {
          clientDocumentsResults.textContent =
            "No uploaded documents found for " + clientId + ".";
          clientDocumentsStatus.textContent =
            "No uploaded documents found.";
          return;
        }
        const table = document.createElement("table");
        table.className = "client-documents-table";
        table.innerHTML =
          "<thead><tr><th>Filename</th><th>Category</th><th>Uploaded</th><th>Type</th><th>Size</th><th>Status</th><th>Action</th></tr></thead>";
        const tbody = document.createElement("tbody");
        rows.forEach((row) => {
          const tr = document.createElement("tr");
          const filename = row.original_filename || "document";
          const uploaded = row.uploaded_at
            ? new Date(row.uploaded_at).toLocaleString()
            : "—";
          const size = typeof row.size_bytes === "number"
            ? formatFileSize(row.size_bytes)
            : "—";
          tr.innerHTML =
            "<td>" + escapeHtml(filename) + "</td>" +
            "<td>" + escapeHtml(row.category || "Other") + "</td>" +
            "<td>" + escapeHtml(uploaded) + "</td>" +
            "<td>" + escapeHtml(row.content_type || "—") + "</td>" +
            "<td>" + escapeHtml(size) + "</td>" +
            "<td>Pending review</td>" +
            "<td></td>";
          const download = document.createElement("button");
          download.className = "client-document-download";
          download.type = "button";
          download.textContent = "Download";
          download.addEventListener("click", async () => {
            download.disabled = true;
            try {
              const downloadResponse = await fetch(
                "/api/documents/" +
                encodeURIComponent(row.id) +
                "/download"
              );
              const downloadData = await downloadResponse.json();
              if (!downloadResponse.ok) {
                throw new Error(
                  extractErrorDetail(downloadData, downloadResponse.status)
                );
              }
              window.open(downloadData.download_url, "_blank", "noopener");
            } catch (error) {
              clientDocumentsStatus.textContent = error.message;
            } finally {
              download.disabled = false;
            }
          });
          tr.lastElementChild.appendChild(download);
          tbody.appendChild(tr);
        });
        table.appendChild(tbody);
        clientDocumentsResults.textContent = "";
        clientDocumentsResults.appendChild(table);
        clientDocumentsStatus.textContent =
          rows.length + " uploaded document(s) found.";
      } catch (error) {
        clientDocumentsResults.textContent = error.message;
        clientDocumentsStatus.textContent = error.message;
      } finally {
        setClientDocumentsBusy(false, "");
      }
    }

    downloadZipMain.addEventListener("click", downloadAllClientDocuments);
    downloadZipArrow.addEventListener("click", () => {
      if (clientDocumentsInProgress) return;
      const open = !clientDocumentsMenu.hidden;
      clientDocumentsMenu.hidden = open;
      downloadZipArrow.setAttribute("aria-expanded", String(!open));
    });
    clientDocumentsMenu.addEventListener("click", (event) => {
      const button = event.target.closest("[data-document-action]");
      if (!button) return;
      if (button.dataset.documentAction === "view") {
        viewClientDocuments();
      } else {
        downloadAllClientDocuments();
      }
    });
    clientDocumentsPanelClose.addEventListener("click", () => {
      clientDocumentsPanel.hidden = true;
    });
    document.addEventListener("click", (event) => {
      if (
        !clientDocumentsMenu.hidden &&
        !event.target.closest(".client-documents-action")
      ) {
        closeClientDocumentsMenu();
      }
    });

    chatForm.addEventListener("submit", (event) => {
      event.preventDefault();
      sendMessage();
    });

    uploadButton.addEventListener("click", () => {
      uploadStatus.textContent = "";
      uploadDialog.showModal();
      document.getElementById("uploadClientId").focus();
    });

    uploadClose.addEventListener("click", () => uploadDialog.close());

    uploadDialog.addEventListener("click", (event) => {
      if (event.target === uploadDialog) uploadDialog.close();
    });

    downloadAllButton.addEventListener("click", async () => {
      const clientId = document.getElementById("uploadClientId").value.trim();
      if (!clientId) {
        uploadStatus.textContent = "Enter a client ID first.";
        return;
      }
      downloadAllButton.disabled = true;
      downloadAllButton.textContent = "Preparing ZIP...";
      uploadStatus.textContent = "";
      try {
        const response = await fetch(
          "/api/documents/client/" + encodeURIComponent(clientId) + "/download-all"
        );
        if (!response.ok) {
          const data = await response.json();
          throw new Error(data.detail || "Archive generation failed.");
        }
        const blob = await response.blob();
        const downloadUrl = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = downloadUrl;
        anchor.download = clientId + "_Documents.zip";
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(downloadUrl);
        uploadStatus.textContent = "Download prepared.";
      } catch (error) {
        uploadStatus.textContent = error.message;
      } finally {
        downloadAllButton.disabled = false;
        downloadAllButton.textContent = "Download All Documents";
      }
    });

    function formatFileSize(bytes) {
      if (bytes < 1024) return bytes + " B";
      if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
      return (bytes / (1024 * 1024)).toFixed(1) + " MB";
    }

    function renderSelectedFiles() {
      selectedFiles.textContent = "";
      pendingUploadFiles.forEach((file, index) => {
        const row = document.createElement("div");
        row.className = "selected-file";
        const name = document.createElement("span");
        name.className = "selected-file-name";
        name.textContent = file.name + " · " + formatFileSize(file.size);
        const remove = document.createElement("button");
        remove.className = "remove-file";
        remove.type = "button";
        remove.textContent = "Remove";
        remove.addEventListener("click", () => {
          pendingUploadFiles.splice(index, 1);
          renderSelectedFiles();
        });
        row.append(name, remove);
        selectedFiles.appendChild(row);
      });
    }

    uploadFile.addEventListener("change", () => {
      pendingUploadFiles = Array.from(uploadFile.files);
      uploadFile.value = "";
      renderSelectedFiles();
    });

    uploadForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (uploadInProgress) return;
      if (!pendingUploadFiles.length) {
        uploadStatus.textContent = "Select at least one file.";
        return;
      }
      uploadInProgress = true;
      uploadSubmit.disabled = true;
      uploadStatus.textContent = "Uploading...";
      const formData = new FormData();
      formData.append("client_id", document.getElementById("uploadClientId").value);
      formData.append("category", document.getElementById("uploadCategory").value);
      pendingUploadFiles.forEach((file) => formData.append("files", file, file.name));

      try {
        const response = await fetch("/api/documents/upload/batch", {
          method: "POST",
          headers: { "X-CSRF-Token": getCsrfToken() },
          body: formData
        });
        const data = await response.json();
        if (!response.ok) {
          throw new Error(data.detail || "Upload failed.");
        }
        uploadStatus.textContent = "";
        const successfulIndexes = new Set();
        data.results.forEach((result) => {
          const row = document.createElement("div");
          row.className = "upload-result " + (result.success ? "success" : "failure");
          row.textContent = result.filename + ": " +
            (result.success ? "Uploaded" : result.error);
          uploadStatus.appendChild(row);
          if (result.success) successfulIndexes.add(result.index);
        });
        pendingUploadFiles = pendingUploadFiles.filter(
          (_, index) => !successfulIndexes.has(index)
        );
        renderSelectedFiles();
      } catch (error) {
        uploadStatus.textContent = error.message;
      } finally {
        uploadInProgress = false;
        uploadSubmit.disabled = false;
      }
    });

    input.addEventListener("input", autoResizeInput);

    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        sendMessage();
      }
    });

    mobileMenu.addEventListener("click", openMenu);
    drawerClose.addEventListener("click", closeMenu);
    overlay.addEventListener("click", closeMenu);

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && sidebar.classList.contains("open")) {
        closeMenu();
      }
    });

    document.querySelectorAll(".nav-item").forEach((button) => {
      button.addEventListener("click", () => {
        document.querySelectorAll(".nav-item").forEach((item) => {
          item.classList.remove("active");
        });
        button.classList.add("active");
        closeMenu();

        const section = button.dataset.section;
        if (section && section !== "Assistant" && !waitingForApproval) {
          input.value = `Help me with ${section.toLowerCase()}`;
          autoResizeInput();
          input.focus();
        }
      });
    });

    document.querySelectorAll(".quick-prompt").forEach((button) => {
      button.addEventListener("click", () => {
        if (waitingForApproval || isSubmitting) return;
        input.value = button.dataset.prompt || "";
        autoResizeInput();
        input.focus();
      });
    });

    document.getElementById("logoutButton").addEventListener("click", async () => {
      const csrf = document.cookie.split("; ").find((item) => item.startsWith("ca_csrf="));
      const token = csrf ? decodeURIComponent(csrf.split("=")[1]) : "";
      try {
        const response = await fetch("/api/auth/logout", {
          method: "POST",
          headers: { "X-CSRF-Token": token }
        });
        if (!response.ok) throw new Error("Logout failed.");
        window.location.reload();
      } catch (error) {
        notice.textContent = error.message;
      }
    });

    const profileName = document.getElementById("profileName");
    const profileAvatar = document.getElementById("profileAvatar");
    profileAvatar.textContent = initialsForName(profileName.textContent);

    checkHealth();
  </script>
</body>
</html>
"""

    html = html.replace("{{STAFF_NAME}}", html_escape(staff.name))
    html = html.replace("{{STAFF_ROLE}}", html_escape(staff.role))
    html = html.replace("{{FIRM_ID}}", html_escape(staff.firm_id))
    response = HTMLResponse(html)
    for cookie in temp_response.headers.getlist("set-cookie"):
        response.headers.append("set-cookie", cookie)
    return response


@app.get("/register", response_class=HTMLResponse)
def registration_page():
    return HTMLResponse(STAFF_REGISTER_DESIGN)


@app.get("/admin", response_class=HTMLResponse)
async def platform_admin_page(request: Request):
    temp_response = Response()
    try:
        admin = await get_current_platform_admin(request, temp_response)
    except auth.AuthError:
        return HTMLResponse(ADMIN_LOGIN_DESIGN)
    html = ADMIN_DASHBOARD_DESIGN.replace("{{ADMIN_NAME}}", html_escape(admin.name))
    response = HTMLResponse(html)
    for cookie in temp_response.headers.getlist("set-cookie"):
        response.headers.append("set-cookie", cookie)
    return response


# =============================================================================
# HEALTH CHECK ENDPOINT
# =============================================================================

@app.post("/api/auth/login")
def auth_login(body: LoginIn, request: Request, response: Response):
    """Authenticate a CA staff member and create secure browser cookies."""

    client_ip = request.client.host if request.client else "unknown"
    try:
        auth.check_login_rate_limit(client_ip)
        session = auth.login(body.email.strip().lower(), body.password)
        staff = auth.get_staff(session.user_id)
    except auth.AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    if staff.status != "active":
        try:
            auth.logout(session.access_token)
        except auth.AuthError:
            pass
        raise HTTPException(
            status_code=403,
            detail="This CA staff account is inactive.",
        )

    _set_session_cookies(response, request, session, body.remember)
    csrf = auth.csrf_token()
    response.set_cookie(
        "ca_csrf",
        csrf,
        httponly=False,
        secure=_secure_cookie(request),
        samesite="lax",
        path="/",
    )
    return {
        "name": staff.name,
        "email": staff.email,
        "firm_id": staff.firm_id,
        "role": staff.role,
    }


@app.post("/api/registration-requests")
def submit_registration_request(
    body: RegistrationIn,
    request: Request,
):
    client_ip = request.client.host if request.client else "unknown"
    try:
        registration.check_registration_rate_limit(client_ip)
        registration.submit_registration(body.model_dump())
    except registration.RegistrationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {
        "message": (
            "Your registration request has been submitted successfully. "
            "Our team will review your application and contact you."
        )
    }


@app.post("/api/platform-admin/login")
def platform_admin_login(body: LoginIn, request: Request, response: Response):
    client_ip = request.client.host if request.client else "unknown"
    try:
        auth.check_login_rate_limit(client_ip)
        session = auth.login(body.email.strip().lower(), body.password)
        admin = auth.get_platform_admin(session.user_id)
    except auth.AuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    response.set_cookie(
        "pa_access",
        session.access_token,
        httponly=True,
        secure=_secure_cookie(request),
        samesite="lax",
        path="/",
        max_age=session.expires_in,
    )
    response.set_cookie(
        "pa_refresh",
        session.refresh_token,
        httponly=True,
        secure=_secure_cookie(request),
        samesite="lax",
        path="/",
        max_age=2592000,
    )
    csrf = auth.csrf_token()
    response.set_cookie(
        "pa_csrf",
        csrf,
        httponly=False,
        secure=_secure_cookie(request),
        samesite="lax",
        path="/",
    )
    return {"name": admin.name, "email": admin.email}


@app.post(
    "/api/platform-admin/logout",
    dependencies=[Depends(require_platform_admin_csrf)],
)
def platform_admin_logout(request: Request, response: Response):
    access_token = request.cookies.get("pa_access")
    refresh_token = request.cookies.get("pa_refresh")
    if access_token:
        auth.logout(access_token, refresh_token)
    _clear_platform_admin_cookies(response)
    return {"ok": True}


@app.get("/api/admin/registration-requests")
def admin_registration_requests(
    admin: PlatformAdmin = Depends(get_current_platform_admin),
):
    try:
        return {"requests": registration.list_requests()}
    except registration.RegistrationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.post(
    "/api/admin/registration-requests/{request_id}/approve",
    dependencies=[Depends(require_platform_admin_csrf)],
)
def admin_approve_registration(
    request_id: str,
    admin: PlatformAdmin = Depends(get_current_platform_admin),
):
    redirect_to = os.getenv(
        "SUPABASE_INVITE_REDIRECT_URL",
        "",
    ).strip()
    parsed_redirect = urlparse(redirect_to)
    production = (
        os.getenv("ENVIRONMENT", "development").strip().lower() == "production"
        or os.getenv("RENDER", "").strip().lower() == "true"
    )
    if (
        not redirect_to
        or parsed_redirect.scheme not in {"http", "https"}
        or not parsed_redirect.netloc
    ):
        raise HTTPException(
            status_code=503,
            detail="Invitation redirect URL is not configured.",
        )
    if production and (
        parsed_redirect.scheme != "https"
        or parsed_redirect.hostname in {"localhost", "127.0.0.1"}
    ):
        raise HTTPException(
            status_code=503,
            detail="Production invitation redirect URL must use HTTPS.",
        )
    try:
        result = registration.approve_request(
            request_id,
            admin.auth_user_id,
            redirect_to,
        )
    except registration.RegistrationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"request": result}


@app.post(
    "/api/admin/registration-requests/{request_id}/reject",
    dependencies=[Depends(require_platform_admin_csrf)],
)
def admin_reject_registration(
    request_id: str,
    body: RejectRegistrationIn,
    admin: PlatformAdmin = Depends(get_current_platform_admin),
):
    try:
        result = registration.reject_request(
            request_id,
            admin.auth_user_id,
            body.reason,
        )
    except registration.RegistrationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"request": result}


@app.post(
    "/api/auth/logout",
    dependencies=[Depends(require_csrf)],
)
def auth_logout(request: Request, response: Response):
    """Revoke the current Supabase session and clear browser cookies."""

    access_token = request.cookies.get("ca_access")
    refresh_token = request.cookies.get("ca_refresh")
    if access_token:
        auth.logout(access_token, refresh_token)
    _clear_auth_cookies(response)
    return {"ok": True}

@app.get("/health")
def health():
    return {"ok": True}


# =============================================================================
# DOCUMENT ENDPOINTS
# =============================================================================

async def _upload_one(
    *,
    file: UploadFile,
    client_id: str,
    category: str,
    firm_id: str,
    check_client: bool = True,
):
    client_id = client_id.strip()
    category = category.strip()
    if check_client:
        access = document_service.client_access(client_id, firm_id)

        if access == "unknown":
            raise HTTPException(status_code=404, detail="Client not found.")
        if access == "cross_firm":
            raise HTTPException(
                status_code=403,
                detail="Client does not belong to the configured firm.",
            )

    content = await file.read(storage.MAX_FILE_SIZE + 1)
    if len(content) > storage.MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413,
            detail="File exceeds the 10 MB size limit.",
        )

    try:
        upload = storage.upload_document(
            firm_id=firm_id,
            client_id=client_id,
            category=category,
            filename=file.filename or "",
            content=content,
            content_type=file.content_type or "",
        )
    except storage.StorageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record = {
        "firm_id": firm_id,
        "client_id": client_id,
        "category": category,
        "original_filename": upload["filename"],
        "storage_path": upload["storage_path"],
        "bucket": upload["bucket"],
        "content_type": upload["content_type"],
        "size_bytes": upload["size_bytes"],
    }

    try:
        return document_service.insert_document(record)
    except document_service.DocumentServiceError as exc:
        try:
            storage.delete_document(upload["storage_path"])
        except storage.StorageError as cleanup_exc:
            raise HTTPException(
                status_code=502,
                detail=(
                    "Metadata persistence failed and uploaded object "
                    "cleanup also failed."
                ),
            ) from cleanup_exc
        raise HTTPException(
            status_code=502,
            detail="Unable to persist uploaded document metadata.",
        ) from exc


@app.post(
    "/api/documents/upload",
    status_code=201,
    dependencies=[Depends(require_csrf)],
)
async def upload_document(
    client_id: str = Form(...),
    category: str = Form(...),
    file: UploadFile = File(...),
    staff: Staff = Depends(get_current_staff),
):
    """Preserve the existing single-file upload endpoint."""

    return await _upload_one(
        file=file,
        client_id=client_id,
        category=category,
        firm_id=staff.firm_id,
    )


@app.post(
    "/api/documents/upload/batch",
    status_code=207,
    dependencies=[Depends(require_csrf)],
)
async def upload_documents_batch(
    client_id: str = Form(...),
    category: str = Form(...),
    files: list[UploadFile] = File(...),
    staff: Staff = Depends(get_current_staff),
):
    """Upload each file independently and return per-file results."""

    client_id = client_id.strip()
    category = category.strip()
    access = document_service.client_access(client_id, staff.firm_id)

    if access == "unknown":
        raise HTTPException(status_code=404, detail="Client not found.")
    if access == "cross_firm":
        raise HTTPException(
            status_code=403,
            detail="Client does not belong to the configured firm.",
        )

    results = []
    for index, file in enumerate(files):
        try:
            document = await _upload_one(
                file=file,
                client_id=client_id,
                category=category,
                firm_id=staff.firm_id,
                check_client=False,
            )
            results.append({
                "index": index,
                "filename": file.filename or "",
                "success": True,
                "document": document,
            })
        except HTTPException as exc:
            results.append({
                "index": index,
                "filename": file.filename or "",
                "success": False,
                "error": exc.detail,
            })

    return {"results": results}


@app.get("/api/documents")
def list_documents(
    client_id: str,
    staff: Staff = Depends(get_current_staff),
):
    client_id = client_id.strip()
    access = document_service.client_access(client_id, staff.firm_id)

    if access == "unknown":
        raise HTTPException(status_code=404, detail="Client not found.")
    if access == "cross_firm":
        raise HTTPException(
            status_code=403,
            detail="Client does not belong to the configured firm.",
        )

    try:
        rows = document_service.list_documents(client_id, staff.firm_id)
    except document_service.DocumentServiceError as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to list uploaded documents.",
        ) from exc

    return {"documents": rows}


def _safe_zip_filename(filename: str) -> str:
    """Return a safe filename for ZIP entries."""

    name = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    name = name.strip("._")
    return name[:150] or "document"


def _unique_zip_filename(
    used_names: set[str],
    filename: str,
) -> str:
    """Prevent ZIP duplicate names by adding a numeric suffix."""

    safe_name = _safe_zip_filename(filename)
    if safe_name not in used_names:
        used_names.add(safe_name)
        return safe_name

    stem = safe_name.rsplit(".", 1)[0]
    extension = (
        "." + safe_name.rsplit(".", 1)[1]
        if "." in safe_name
        else ""
    )
    counter = 2
    while True:
        candidate = f"{stem}_{counter}{extension}"
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate
        counter += 1


@app.get("/api/documents/client/{client_id}/download-all")
def download_all_documents(
    client_id: str,
    staff: Staff = Depends(get_current_staff),
):
    """Generate an in-memory ZIP for one configured-firm client."""

    client_id = client_id.strip()
    access = document_service.client_access(client_id, staff.firm_id)

    if access == "unknown":
        raise HTTPException(status_code=404, detail="Client not found.")
    if access == "cross_firm":
        raise HTTPException(
            status_code=403,
            detail="Client does not belong to the configured firm.",
        )

    try:
        rows = document_service.list_documents(client_id, staff.firm_id)
    except document_service.DocumentServiceError as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to retrieve uploaded documents.",
        ) from exc

    if not rows:
        raise HTTPException(
            status_code=404,
            detail="No uploaded documents found for this client.",
        )

    archive = io.BytesIO()
    used_names = {
        "ITR": set(),
        "GST": set(),
        "Other": set(),
    }
    included = 0
    missing = 0

    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for row in rows:
            if (
                row.get("firm_id") != staff.firm_id
                or row.get("client_id") != client_id
            ):
                continue

            category = row.get("category")
            if category not in used_names:
                category = "Other"

            storage_path = row.get("storage_path")
            if not isinstance(storage_path, str):
                missing += 1
                continue

            try:
                content = storage.download_document(storage_path)
            except storage.StorageError:
                missing += 1
                continue

            original_filename = row.get("original_filename")
            if not isinstance(original_filename, str):
                original_filename = storage_path.rsplit("/", 1)[-1]
            filename = _unique_zip_filename(
                used_names[category],
                original_filename,
            )
            zip_file.writestr(f"{category}/{filename}", content)
            included += 1

    if included == 0:
        detail = (
            "No accessible uploaded documents found for this client."
            if missing
            else "No uploaded documents found for this client."
        )
        raise HTTPException(status_code=404, detail=detail)

    archive.seek(0)
    safe_client_id = re.sub(r"[^A-Za-z0-9_-]", "_", client_id)
    filename = f"{safe_client_id}_Documents.zip"
    return Response(
        content=archive.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@app.get("/api/documents/{document_id}/download")
def download_document(
    document_id: str,
    staff: Staff = Depends(get_current_staff),
):
    try:
        row = document_service.get_document(document_id, staff.firm_id)
    except document_service.DocumentServiceError as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to retrieve uploaded document metadata.",
        ) from exc

    if (
        row is None
        or         row.get("firm_id") != staff.firm_id
    ):
        raise HTTPException(status_code=404, detail="Document not found.")

    try:
        download_url = storage.create_download_url(
            row["storage_path"],
            expires_in=300,
        )
    except (storage.StorageError, KeyError) as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to create secure download URL.",
        ) from exc

    return {"download_url": download_url}


# =============================================================================
# CHAT ENDPOINT
# =============================================================================

@app.post("/chat", dependencies=[Depends(require_csrf)])
def chat(
    body: ChatIn,
    staff: Staff = Depends(get_current_staff),
):
    config = get_trace_config(body.thread_id, staff.firm_id)

    out = graph.invoke(
        {"messages": [HumanMessage(content=body.message)]},
        config,
    )
    flush_langfuse(langfuse_client)

    reply = content_to_text(out["messages"][-1].content)

    return format_response(reply, out.get("pending_action"))


# =============================================================================
# HUMAN APPROVAL ENDPOINT
# =============================================================================

@app.post("/approve", dependencies=[Depends(require_csrf)])
def approve(
    body: ApproveIn,
    staff: Staff = Depends(get_current_staff),
):
    config = get_trace_config(body.thread_id, staff.firm_id)

    if not body.approve:
        state = graph.get_state(config)
        pending_action = state.values.get("pending_action")

        if pending_action:
            graph.update_state(
                config,
                {
                    "messages": [
                        ToolMessage(
                            content="Action rejected by human approval.",
                            tool_call_id=pending_action["id"],
                        )
                    ],
                    "pending_action": None,
                    "approved": False,
                },
            )

        return format_response("Action rejected. Nothing was executed.")

    graph.update_state(
        config,
        {"approved": True},
        as_node="agent",
    )

    out = graph.invoke(None, config)
    flush_langfuse(langfuse_client)

    reply = content_to_text(out["messages"][-1].content)

    return format_response(reply, out.get("pending_action"))

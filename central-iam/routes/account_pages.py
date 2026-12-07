import binascii
import html
import time
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi import APIRouter, HTTPException, Request
from iam.config import COOKIE_SECURE, LOGOUT_COOKIE_NAMES, PASSWORD_MIN_LENGTH
from iam.templates_common import account_page, escape_or_dash
from iam.icons import card_icon_html
from iam.audit import audit
from iam.db import db
from iam.avatar import delete_avatar_file, save_avatar_file
from iam.session import force_password_change_redirect, user_from_session
from iam.security import form_data, form_token, hash_password, password_policy_error, verify_form_token, verify_password


router = APIRouter()


def _theme_preference(user) -> str | None:
    value = user["theme_preference"] if "theme_preference" in user.keys() else None
    return value if value in {"light", "dark"} else None


@router.get("/api/profile/theme", response_class=JSONResponse)
def profile_theme(request: Request):
    user = user_from_session(request)
    if not user:
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)
    if force_password_change_redirect(user):
        return JSONResponse({"detail": "Password change required"}, status_code=403)
    return {
        "theme": _theme_preference(user),
        "csrf_token": form_token(f"profile-theme-{user['id']}"),
    }


@router.post("/api/profile/theme", response_class=JSONResponse)
async def update_profile_theme(request: Request):
    user = user_from_session(request)
    if not user:
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)
    if force_password_change_redirect(user):
        return JSONResponse({"detail": "Password change required"}, status_code=403)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"profile-theme-{user['id']}"):
        return JSONResponse({"detail": "Invalid or expired form"}, status_code=400)
    theme = data.get("theme", "").strip()
    if theme not in {"light", "dark"}:
        return JSONResponse({"detail": "Invalid theme"}, status_code=400)
    with db() as conn:
        conn.execute("UPDATE users SET theme_preference=? WHERE id=?", (theme, user["id"]))
    audit("profile_update", True, request, user["username"], detail=f"theme preference updated to {theme}")
    return {"ok": True, "theme": theme}


@router.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    blocked = force_password_change_redirect(user)
    if blocked:
        return blocked
    csrf = form_token(f"profile-{user['id']}")
    avatar_filename = user["avatar_filename"] if "avatar_filename" in user.keys() else None
    avatar_src = f"/avatar/{html.escape(avatar_filename)}" if avatar_filename else ""
    initial = html.escape((user["display_name"] or user["username"])[0].upper())
    preview_content = f'<img src="{avatar_src}" alt="目前的大頭照">' if avatar_src else f'<span>{initial}</span>'
    remove_option = '<label class="remove"><input type="checkbox" name="remove_avatar" value="1"> 移除目前的大頭照</label>' if avatar_filename else ""
    # 部門／職稱／帳號建立時間：資料庫早就有這幾欄，但過去使用者本人完全
    # 沒有地方看得到自己的值（只有管理者在 /admin/users 列表看得到）。這裡
    # 只唯讀顯示，不開放使用者自己改——部門職稱應該由 IT/HR 控管，不然
    # 使用者可以自己把職稱改成任何頭銜。管理者目前也還沒有事後編輯既有
    # 帳號這兩個欄位的介面，所以沒填過的帳號會用 escape_or_dash() 顯示
    # 「—」，是預期中的正常狀態，不是 bug，不用另外加錯誤處理。
    created_at_text = html.escape(time.strftime("%Y-%m-%d", time.localtime(user["created_at"])))
    info_rows = "".join(
        f'<div class="info-row"><span class="info-label">{label}</span><span class="info-value">{escape_or_dash(value)}</span></div>'
        for label, value in (
            ("部門", user["department"]),
            ("職稱", user["job_title"]),
            # 公司電子郵件同樣唯讀：由帳號建立或批次匯入資料寫入，使用者
            # 不能自己改——否則取得這個登入狀態的人可以改信箱再申請重設密碼。
            ("電子郵件", user["email"]),
        )
    ) + f'<div class="info-row"><span class="info-label">帳號建立於</span><span class="info-value">{created_at_text}</span></div>'
    return account_page("個人設定", f"""
    <style>
    .photo-preview{{width:112px;height:112px;border-radius:50%;overflow:hidden;background:#eb670e;color:white;display:grid;place-items:center;font-size:38px;font-weight:800;border:4px solid rgba(255,255,255,.25);margin:20px auto;cursor:pointer;position:relative}}.photo-preview:hover::after{{content:'更換照片';position:absolute;inset:0;background:#092f3bad;color:white;display:grid;place-items:center;font-size:14px}}.photo-preview img{{width:100%;height:100%;object-fit:cover}}#avatar_file{{display:none}}.remove{{font-weight:500;color:#9fa4d1;display:flex;gap:8px;align-items:center;justify-content:center}}.remove input{{width:auto}}
    .crop-modal{{display:none;position:fixed;inset:0;background:#071b27cc;z-index:50;align-items:center;justify-content:center;padding:20px}}.crop-modal.open{{display:flex}}.crop-card{{width:min(440px,100%);background:white;color:#1a2033;border-radius:22px;padding:24px;box-shadow:0 28px 80px #0007}}.crop-card h2{{margin:0 0 18px;color:#1a2033}}.crop-stage{{width:320px;max-width:100%;aspect-ratio:1;margin:auto;border-radius:50%;overflow:hidden;background:#172b35;touch-action:none;cursor:grab}}#crop-canvas{{width:100%;height:100%;display:block}}.zoom{{margin:18px 0}}.crop-actions{{display:grid;grid-template-columns:1fr 1fr;gap:10px}}.crop-actions button{{margin:0}}.crop-actions .cancel{{background:#e8eef0;color:#294452}}
    .info-block{{background:rgba(8,10,32,.35);border:1px solid rgba(255,255,255,.1);border-radius:14px;padding:0 16px;margin:20px 0 4px}}
    .info-row{{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:13px 0;border-bottom:1px solid rgba(255,255,255,.08)}}
    .info-row:last-child{{border-bottom:0}}
    .info-label{{font-size:13px;color:#9fa4d1;font-weight:650}}
    .info-value{{font-size:14px;color:#ffffff;font-weight:750;text-align:right}}
    .info-value .muted{{color:#6b6f96;font-weight:650}}
    </style>
    <div class="brand">ACCOUNT SETTINGS</div><h1>個人設定</h1>
    <div class="info-block">{info_rows}</div>
    <p class="muted" style="font-size:12px;margin:8px 4px 0">電子郵件由管理者維護，用於接收密碼重設信；若有誤或尚未登記，請洽系統管理者。</p>
    <section class="theme-setting" aria-labelledby="theme-setting-title">
      <div class="theme-setting-head"><div><h2 id="theme-setting-title">介面外觀</h2><p>選擇AI 工具間的顯示模式</p></div></div>
      <div class="theme-options" role="radiogroup" aria-label="介面外觀">
        <button class="theme-option" type="button" data-theme-option="light" role="radio" aria-checked="false">
          <span class="theme-preview theme-preview-light"><i></i><b></b><em></em></span>
          <span class="theme-option-copy"><strong>淺色</strong><small>明亮清楚，適合日間使用</small></span><span class="theme-check"></span>
        </button>
        <button class="theme-option" type="button" data-theme-option="dark" role="radio" aria-checked="false">
          <span class="theme-preview theme-preview-dark"><i></i><b></b><em></em></span>
          <span class="theme-option-copy"><strong>深色</strong><small>降低亮度，適合低光環境</small></span><span class="theme-check"></span>
        </button>
      </div>
      <p class="theme-storage-note">外觀偏好會自動儲存在個人設定，並同步到其他裝置。</p>
    </section>
    <form id="profile-form" method="post" action="/profile"><input type="hidden" name="csrf_token" value="{html.escape(csrf)}"><input id="profile-theme-preference" type="hidden" name="theme_preference" value="{html.escape(_theme_preference(user) or '')}"><input id="avatar_data" type="hidden" name="avatar_data"><input id="avatar_file" type="file" accept="image/jpeg,image/png,image/webp">
    <label>個人大頭照</label><div id="photo-preview" class="photo-preview" role="button" tabindex="0" aria-label="選擇並調整大頭照">{preview_content}</div>{remove_option}
    <label for="display_name">姓名／顯示名稱</label><input id="display_name" name="display_name" maxlength="100" value="{html.escape(user['display_name'])}" required><button id="save-profile" type="submit">儲存個人設定</button></form><a class="button secondary" href="/security">密碼與登入安全</a><div class="links"><a href="/portal">返回系統總覽</a></div>
    <div id="crop-modal" class="crop-modal" role="dialog" aria-modal="true"><div class="crop-card"><h2>調整大頭照</h2><div id="crop-stage" class="crop-stage"><canvas id="crop-canvas" width="512" height="512"></canvas></div><input id="zoom" class="zoom" type="range" min="1" max="3" step="0.01" value="1" aria-label="縮放照片"><div class="crop-actions"><button id="crop-cancel" class="cancel" type="button">取消</button><button id="crop-confirm" type="button">套用照片</button></div></div></div>
    <script>
    const fileInput=document.getElementById('avatar_file'),avatarData=document.getElementById('avatar_data'),preview=document.getElementById('photo-preview'),modal=document.getElementById('crop-modal'),canvas=document.getElementById('crop-canvas'),ctx=canvas.getContext('2d'),zoom=document.getElementById('zoom');let image=null,baseScale=1,offsetX=0,offsetY=0,dragging=false,lastX=0,lastY=0;
    function choosePhoto(){{fileInput.click()}}preview.addEventListener('click',choosePhoto);preview.addEventListener('keydown',e=>{{if(e.key==='Enter'||e.key===' '){{e.preventDefault();choosePhoto()}}}});
    function draw(){{if(!image)return;ctx.clearRect(0,0,512,512);const scale=baseScale*Number(zoom.value),w=image.naturalWidth*scale,h=image.naturalHeight*scale;const limitX=Math.max(0,(w-512)/2),limitY=Math.max(0,(h-512)/2);offsetX=Math.max(-limitX,Math.min(limitX,offsetX));offsetY=Math.max(-limitY,Math.min(limitY,offsetY));ctx.drawImage(image,(512-w)/2+offsetX,(512-h)/2+offsetY,w,h)}}
    fileInput.addEventListener('change',()=>{{const file=fileInput.files[0];if(!file)return;if(file.size>2*1024*1024){{alert('圖片不可超過 2 MB');fileInput.value='';return}}if(!['image/jpeg','image/png','image/webp'].includes(file.type)){{alert('只支援 JPG、PNG 或 WebP 圖片');fileInput.value='';return}}const reader=new FileReader();reader.onload=()=>{{image=new Image();image.onload=()=>{{baseScale=Math.max(512/image.naturalWidth,512/image.naturalHeight);offsetX=offsetY=0;zoom.value=1;draw();modal.classList.add('open')}};image.src=reader.result}};reader.readAsDataURL(file)}});
    function point(e){{const r=canvas.getBoundingClientRect(),p=e.touches?e.touches[0]:e;return{{x:(p.clientX-r.left)*512/r.width,y:(p.clientY-r.top)*512/r.height}}}}function start(e){{dragging=true;const p=point(e);lastX=p.x;lastY=p.y}}function move(e){{if(!dragging)return;e.preventDefault();const p=point(e);offsetX+=p.x-lastX;offsetY+=p.y-lastY;lastX=p.x;lastY=p.y;draw()}}function end(){{dragging=false}}canvas.addEventListener('mousedown',start);canvas.addEventListener('mousemove',move);window.addEventListener('mouseup',end);canvas.addEventListener('touchstart',start,{{passive:true}});canvas.addEventListener('touchmove',move,{{passive:false}});canvas.addEventListener('touchend',end);zoom.addEventListener('input',draw);
    document.getElementById('crop-cancel').onclick=()=>{{modal.classList.remove('open');fileInput.value=''}};document.getElementById('crop-confirm').onclick=()=>{{draw();avatarData.value=canvas.toDataURL('image/jpeg',.9);preview.innerHTML='';const img=document.createElement('img');img.src=avatarData.value;img.alt='新大頭照預覽';preview.appendChild(img);modal.classList.remove('open')}};
    </script>
    """)


@router.post("/profile", response_class=HTMLResponse)
async def update_profile(request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    blocked = force_password_change_redirect(user)
    if blocked:
        return blocked
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"profile-{user['id']}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    display_name = data.get("display_name", "").strip()
    if not display_name or len(display_name) > 100:
        return HTMLResponse(account_page("設定錯誤", "<h1>無法儲存</h1><p class='error'>請確認顯示名稱。</p><a href='/profile'>返回修改</a>"), status_code=400)
    theme_preference = data.get("theme_preference", "").strip() or _theme_preference(user)
    if theme_preference not in {None, "light", "dark"}:
        return HTMLResponse(account_page("設定錯誤", "<h1>無法儲存</h1><p class='error'>請確認介面外觀設定。</p><a href='/profile'>返回修改</a>"), status_code=400)
    avatar_filename = user["avatar_filename"] if "avatar_filename" in user.keys() else None
    remove_avatar = data.get("remove_avatar") == "1"
    avatar_data = data.get("avatar_data", "")
    try:
        if remove_avatar:
            delete_avatar_file(avatar_filename)
            avatar_filename = None
        if avatar_data:
            previous_avatar = avatar_filename
            avatar_filename = save_avatar_file(user["id"], avatar_data)
            if previous_avatar != avatar_filename:
                delete_avatar_file(previous_avatar)
    except (ValueError, binascii.Error) as exc:
        return HTMLResponse(account_page("設定錯誤", f"<h1>無法儲存</h1><p class='error'>{html.escape(str(exc))}</p><a href='/profile'>返回修改</a>"), status_code=400)
    with db() as conn:
        conn.execute(
            "UPDATE users SET display_name=?, avatar_filename=?, theme_preference=? WHERE id=?",
            (display_name, avatar_filename, theme_preference, user["id"]),
        )
    audit("profile_update", True, request, user["username"], detail="display profile updated")
    return RedirectResponse("/portal", status_code=303)


def clear_login_cookies(response):
    for cookie_name in LOGOUT_COOKIE_NAMES:
        response.delete_cookie(cookie_name, path="/", secure=COOKIE_SECURE, samesite="lax")
    return response


@router.get("/security", response_class=HTMLResponse)
def security_page(request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    password_csrf = form_token(f"change-password-{user['id']}")
    logout_csrf = form_token(f"logout-all-{user['id']}")
    # 強制變更初始密碼那個當下，登入紀錄跟登出所有裝置一樣沒有意義（頂多
    # 只有這一次登入），畫面上不顯示，也就不用查這張表。
    login_history_section = ""
    if not user["must_change_password"]:
        with db() as conn:
            records = conn.execute(
                """
                SELECT audit_logs.created_at, audit_logs.client_id, audit_logs.success,
                       audit_logs.source_ip, clients.name AS client_name
                FROM audit_logs LEFT JOIN clients ON clients.client_id=audit_logs.client_id
                WHERE audit_logs.username=? AND audit_logs.event='login'
                ORDER BY audit_logs.created_at DESC, audit_logs.id DESC LIMIT 20
                """,
                (user["username"],),
            ).fetchall()
        rows = "".join(
            '<div class="login-row">'
            f'<span class="login-time">{html.escape(time.strftime("%Y-%m-%d %H:%M", time.localtime(row["created_at"])))}</span>'
            f'<span class="login-system">{html.escape(row["client_name"] or "中央平台")}</span>'
            f'<span class="{"login-success" if row["success"] else "login-failed"}">{"成功" if row["success"] else "失敗"}</span>'
            f'<span class="login-ip">{html.escape(row["source_ip"] or "—")}</span>'
            "</div>"
            for row in records
        ) or '<p class="muted" style="margin:0">尚無登入紀錄</p>'
        login_history_section = f'<section class="security-section"><div class="section-title"><span class="section-icon">{card_icon_html("clock")}</span>最近登入紀錄</div><div class="login-list">{rows}</div></section>'
    force_notice = (
        '<p class="error" style="margin-bottom:24px">這是您的初始密碼，請先在下方設定新密碼才能繼續使用平台。'
        '設定完成後系統會將您登出，請用新密碼重新登入。</p>'
        if user["must_change_password"] else ""
    )
    nav_links = "" if user["must_change_password"] else '<div class="links"><a href="/profile">返回個人設定</a><a href="/portal">返回系統總覽</a></div>'
    # 強制變更初始密碼的當下，這個帳號本來就還沒有其他裝置的正常登入
    # session 好登出（頂多是這一次登入本身），登出所有裝置這個區塊在這個
    # 情境沒有意義，畫面上不顯示；一般使用者主動來改密碼時維持原樣。
    logout_all_section = (
        ""
        if user["must_change_password"]
        else f'''<section class="security-section"><div class="section-title"><span class="section-icon">{card_icon_html("device")}</span>登入裝置</div>
        <p class="muted" style="margin:0 0 16px">這個系統一次只允許一個裝置保持登入，在別的裝置重新登入會自動把這裡登出。如果懷疑帳號在其他地方被登入，可以立即登出目前所有連線。</p>
        <form method="post" action="/logout-all"><input type="hidden" name="csrf_token" value="{html.escape(logout_csrf)}"><button class="danger" type="submit">登出所有裝置</button></form></section>'''
    )
    return account_page("密碼與登入安全", f"""
    <style>
    main{{max-width:560px}}
    .security-section{{border-top:1px solid rgba(255,255,255,.14);margin-top:30px;padding-top:26px}}
    .section-title{{display:flex;align-items:center;gap:10px;font-size:16px;font-weight:800;color:#ffffff;margin-bottom:16px}}
    .section-icon{{width:34px;height:34px;border-radius:10px;background:rgba(235,103,14,.16);color:#eb670e;display:grid;place-items:center;font-size:16px;flex-shrink:0}}
    .danger{{background:#a3263d!important}}
    .login-list{{display:flex;flex-direction:column;gap:2px}}
    .login-row{{display:grid;grid-template-columns:auto 1fr auto auto;gap:14px;align-items:center;padding:11px 4px;border-bottom:1px solid rgba(255,255,255,.08);font-size:13px}}
    .login-row:last-child{{border-bottom:0}}
    .login-time{{color:#9fa4d1;white-space:nowrap}}
    .login-system{{color:#ffffff;font-weight:650}}
    .login-success{{color:#4ade80;font-weight:750;white-space:nowrap}}
    .login-failed{{color:#f87171;font-weight:750;white-space:nowrap}}
    .login-ip{{color:#6b6f96;white-space:nowrap}}
    @media(max-width:480px){{.login-row{{grid-template-columns:1fr auto;row-gap:4px}}.login-ip{{display:none}}}}
    </style>
    <div class="brand">SECURITY CENTER</div><h1>密碼與登入安全</h1>
    {force_notice}
    <section class="security-section"><div class="section-title"><span class="section-icon">{card_icon_html("key")}</span>修改密碼</div><form method="post" action="/change-password"><input type="hidden" name="csrf_token" value="{html.escape(password_csrf)}"><label for="current_password">目前密碼</label><input id="current_password" name="current_password" type="password" autocomplete="current-password" required><label for="new_password">新密碼</label><input id="new_password" name="new_password" type="password" minlength="{PASSWORD_MIN_LENGTH}" autocomplete="new-password" required><label for="new_password_confirm">再次輸入新密碼</label><input id="new_password_confirm" name="new_password_confirm" type="password" minlength="{PASSWORD_MIN_LENGTH}" autocomplete="new-password" required><button type="submit">更新密碼</button></form></section>
    {logout_all_section}
    {login_history_section}
    {nav_links}
    """)


@router.post("/change-password", response_class=HTMLResponse)
async def change_password(request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"change-password-{user['id']}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    current_password = data.get("current_password", "")
    new_password = data.get("new_password", "")
    error = password_policy_error(new_password)
    if not verify_password(current_password, user["password_hash"]):
        audit("password_change", False, request, user["username"], detail="current password mismatch")
        return HTMLResponse(account_page("修改密碼失敗", "<h1>修改密碼失敗</h1><p class='error'>目前密碼不正確。</p><a class='button' href='/security'>返回</a>"), status_code=400)
    if error or new_password != data.get("new_password_confirm", ""):
        message = error or "兩次輸入的新密碼不一致。"
        return HTMLResponse(account_page("修改密碼失敗", f"<h1>修改密碼失敗</h1><p class='error'>{html.escape(message)}</p><a class='button' href='/security'>返回</a>"), status_code=400)
    if verify_password(new_password, user["password_hash"]):
        return HTMLResponse(account_page("修改密碼失敗", "<h1>修改密碼失敗</h1><p class='error'>新密碼不可與目前密碼相同。</p><a class='button' href='/security'>返回</a>"), status_code=400)
    with db() as conn:
        conn.execute(
            "UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
            (hash_password(new_password), user["id"]),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
    audit("password_change", True, request, user["username"], detail="all sessions revoked")
    response = HTMLResponse(account_page("密碼更新完成", "<h1>密碼更新完成</h1><p>請使用新密碼重新登入。</p><a class='button' href='/login'>重新登入</a>"))
    return clear_login_cookies(response)


@router.post("/logout-all")
async def logout_all(request: Request):
    user = user_from_session(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    data = await form_data(request)
    if not verify_form_token(data.get("csrf_token", ""), f"logout-all-{user['id']}"):
        raise HTTPException(status_code=400, detail="Invalid or expired form")
    with db() as conn:
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],))
    audit("logout_all", True, request, user["username"], detail="all sessions revoked")
    return clear_login_cookies(RedirectResponse("/login", status_code=303))

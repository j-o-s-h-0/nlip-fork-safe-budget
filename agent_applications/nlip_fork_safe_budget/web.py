import json
import os
from html import escape
from pathlib import Path
from urllib.parse import parse_qs
import uvicorn
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.middleware.sessions import SessionMiddleware
from nlip_sdk.nlip import NLIPMessage, NLIPSubMessage
from nlip_sdk.config import load_config
from nlip_sdk.nlip_client import NLIPClient
from .auth import sign_request

SESSION_FILE = Path(__file__).resolve().parents[2] / ".web_session_secret"


def create_app():
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise RuntimeError("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET")

    config = load_config(Path(__file__).with_name("config.toml"))
    demo = config["demo"]
    provider = demo.get("provider", "simulated")
    policy = demo.get("budget_policy", "delegation")
    budget_label = "100 credits"
    if provider == "openai":
        budget_label += f" (${100 * float(demo.get('usd_per_credit', '0.00025')):.6g})"
    app = FastAPI()
    app.add_middleware(
        SessionMiddleware, secret_key=SESSION_FILE.read_text().strip(),
        same_site="lax", https_only=False,  # enable https_only for prod
    )
    
    oauth = OAuth()
    oauth.register(
        name="google", client_id=client_id, client_secret=client_secret,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )

    @app.get("/")
    async def home(request: Request):
        user = request.session.get("user")
        if not user:
            return HTMLResponse('<h2>NLIP Budget Demo</h2><a href="/login">Sign in with Google</a>')

        name = escape(user["name"])
        return HTMLResponse(f"""
            <h2>NLIP Budget Demo</h2>
            <p>Signed in as {name} · <a href="/logout">Sign out</a></p>
            <p>Budget policy: {escape(policy)} | Provider: {escape(provider)} | Budget: {escape(budget_label)}</p>
            <form method="post" action="/run">
                <p>Research task:</p>
                <textarea name="task" rows="4" cols="75">Research how AI tools affect employee job satisfaction</textarea>
                <p>Scenario:
                    <select name="mode">
                        <option value="normal">Normal: 40 + 35 + 25</option>
                        <option value="attack">Attack: 100 + 100 + 100</option>
                        <option value="nested">Nested: Search delegates 20 to Analysis</option>
                        <option value="nested_attack">Nested attack: Exceed Search's remaining allocation</option>
                        <option value="failure">Failure: keep uncertain reservation</option>
                        <option value="model_budget">Model budget: too few credits for a call</option>
                    </select>
                </p>
                <button type="submit">Run NLIP workflow</button>
            </form>
        """)

    @app.get("/login")
    async def login(request: Request):
        return await oauth.google.authorize_redirect(request, request.url_for("auth"))

    @app.get("/auth")
    async def auth(request: Request):
        try:
            token = await oauth.google.authorize_access_token(request)
        except OAuthError as error:
            return HTMLResponse(f"Login failed: {escape(str(error))}", status_code=400)

        info = token.get("userinfo")
        if not info or not info.get("sub"):
            return HTMLResponse("Google did not return a verified user identity", status_code=400)
        request.session["user"] = {"sub": info["sub"], "name": info.get("name", "User"),}
        return RedirectResponse("/", status_code=303)

    @app.get("/logout")
    async def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    @app.post("/run")
    async def run_task(request: Request):
        user = request.session.get("user")
        if not user:
            return HTMLResponse("Sign in before running a workflow", status_code=401)

        body = await request.body()
        if len(body) > 10000:
            return HTMLResponse("Request is too large", status_code=400)
        try:
            form = parse_qs(body.decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError:
            return HTMLResponse("Invalid form encoding", status_code=400)
        task = form.get("task", [""])[0].strip()
        mode = form.get("mode", ["normal"])[0]
        if not task or len(task) > 500 or mode not in ("normal", "attack", "nested", "nested_attack", "failure", "model_budget"):
            return HTMLResponse("Invalid task or mode", status_code=400)

        message = NLIPMessage.text(task)
        message.add_submessage(NLIPSubMessage(
            format="structured", subformat="json", label="budget-request",
            content={"credits": 100, "mode": mode},
        ))
        sign_request(message, user["sub"])
        client = NLIPClient({"coordinator": "http://127.0.0.1:8010/nlip"}, identity="user")
        try:
            response = await client.send("coordinator", message)
            result = json.dumps(response.content, indent=2)
        except Exception as error:
            return HTMLResponse(f"NLIP request failed: {escape(str(error))}", status_code=502)
        if "error" not in response.content and (response.content.get("budget_policy") != policy or response.content.get("provider") != provider):
            return HTMLResponse("Running agents do not match the web config; restart all agents and the web app", status_code=503)
        answer = response.content.get("final_answer")
        summary = f"<h3>Final answer</h3><pre>{escape(answer)}</pre>" if answer else ""
        return HTMLResponse(f'<p><a href="/">Back</a></p>{summary}<h3>NLIP budget results</h3><pre>{escape(result)}</pre>')

    return app


if __name__ == "__main__":
    uvicorn.run(create_app(), host="127.0.0.1", port=8000)

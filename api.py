from pathlib import Path
import os
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse
from scanner import load_db
app=FastAPI(title="AI-connect Meme Trader V6.4 API",version="6.4.0")
@app.get("/", response_class=HTMLResponse)
def dashboard():
    dashboard_file = Path(__file__).with_name("dashboard.html")
    if not dashboard_file.exists():
        return HTMLResponse("<h2>Dashboard file not found</h2>", status_code=500)
    return HTMLResponse(dashboard_file.read_text(encoding="utf-8"))
def auth(x_app_token):
    expected=os.getenv("APP_API_TOKEN")
    if expected and x_app_token!=expected: raise HTTPException(status_code=401,detail="Invalid app token")
@app.get("/health")
def health(): return {"ok":True,"service":"AI-connect Meme Trader V6.4","version":"6.4.0","mode":"read-only"}
@app.get("/tokens")
def tokens(min_score:int=0,x_app_token:str|None=Header(default=None)):
    auth(x_app_token)
    data=list(load_db().values())
    data=[x for x in data if (x.get("scoring") or {}).get("total",0)>=min_score]
    return sorted(data,key=lambda x:(x.get("scoring") or {}).get("total",0),reverse=True)

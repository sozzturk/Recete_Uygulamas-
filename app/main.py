from fastapi import FastAPI

from app.api.routes import router

app = FastAPI(title="E-Recete Audit API", version="0.1.0")
app.include_router(router)

from functools import lru_cache
from typing import Literal
from pydantic import Field,model_validator
from pydantic_settings import BaseSettings,SettingsConfigDict

class Settings(BaseSettings):
    model_config=SettingsConfigDict(env_file=".env",env_file_encoding="utf-8",extra="ignore")
    app_env:Literal["development","test","production"]="development"
    api_key:str="local-dev-api-key-change-before-production"
    internal_callback_secret:str="local-dev-callback-secret-change-before-production"
    default_tenant_id:str="00000000-0000-4000-8000-000000000001"
    database_url:str="postgresql+asyncpg://gateway:dev-gateway-password@localhost:5432/gateway"
    redis_url:str="redis://localhost:6379/0"
    jasmin_mode:Literal["simulator","http"]="simulator"
    jasmin_http_url:str="http://localhost:1401"
    jasmin_username:str="gateway"
    jasmin_password:str=""
    jasmin_source_addr:str="PL-GW"
    jasmin_dlr_url:str="http://localhost:8000/internal/jasmin/dlr"
    freeswitch_mode:Literal["simulator","esl"]="simulator"
    freeswitch_host:str="localhost"
    freeswitch_port:int=8021
    freeswitch_password:str=""
    sip_jwt_secret:str="local-dev-sip-secret-change-before-production"
    sip_wss_url:str="wss://localhost:7443"
    turn_host:str="localhost"
    turn_port:int=3478
    turn_shared_secret:str="local-dev-turn-secret-change-before-production"
    turn_ttl_seconds:int=Field(default=3600,ge=300,le=86400)
    sms_monthly_budget:int=Field(default=10000,ge=1)
    sms_cost_micropln:int=Field(default=150000,ge=0)
    sms_rate_limit:int=Field(default=30,ge=1)
    sms_rate_window_seconds:int=Field(default=60,ge=1)
    log_level:str="INFO"

    @model_validator(mode="after")
    def production_secrets(self):
        if self.app_env=="production":
            required=(self.api_key,self.internal_callback_secret,self.sip_jwt_secret,self.turn_shared_secret)
            if any(not x or x.startswith("local-dev-") or "change-before-production" in x for x in required):
                raise ValueError("Replace every local development secret before production")
            if self.jasmin_mode=="http" and not self.jasmin_password:
                raise ValueError("JASMIN_PASSWORD required in HTTP mode")
            if self.freeswitch_mode=="esl" and not self.freeswitch_password:
                raise ValueError("FREESWITCH_PASSWORD required in ESL mode")
        return self

@lru_cache
def get_settings()->Settings:
    return Settings()

settings=get_settings()

import hashlib,hmac,ipaddress,secrets,socket,time
from urllib.parse import urlparse
from typing import Any
from .config import reveal_secret,settings

class SecurityError(ValueError):
    pass

def verify_api_key(value:str|None)->bool:
    return bool(value) and hmac.compare_digest(value,reveal_secret(settings.api_key))

def verify_callback_signature(body:bytes,signature:str|None)->bool:
    if not signature:
        return False
    expected=hmac.new(reveal_secret(settings.internal_callback_secret).encode(),body,hashlib.sha256).hexdigest()
    supplied=signature.removeprefix("sha256=")
    return hmac.compare_digest(expected,supplied)

def validate_webhook_url(url:str)->str:
    parsed=urlparse(url)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password:
        raise SecurityError("Webhook must be HTTPS without embedded credentials")
    try:
        hosts={entry[4][0] for entry in socket.getaddrinfo(parsed.hostname,parsed.port or 443,type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise SecurityError("Webhook DNS resolution failed") from exc
    if not hosts or any(not ipaddress.ip_address(host).is_global for host in hosts):
        raise SecurityError("Webhook must resolve only to public IP addresses")
    return url

class SlidingWindowLimiter:
    LUA="""
    redis.call('ZREMRANGEBYSCORE',KEYS[1],0,tonumber(ARGV[1])-tonumber(ARGV[2]))
    local n=redis.call('ZCARD',KEYS[1])
    if n>=tonumber(ARGV[3]) then return 0 end
    redis.call('ZADD',KEYS[1],ARGV[1],ARGV[4])
    redis.call('EXPIRE',KEYS[1],tonumber(ARGV[2])+2)
    return 1
    """
    def __init__(self,redis:Any|None):
        self.redis=redis
        self.local_hits:dict[str,list[float]]={}

    async def check(self,key:str)->None:
        now=time.time()
        if self.redis is None or settings.app_env=="test":
            recent=[item for item in self.local_hits.get(key,[]) if item>now-settings.sms_rate_window_seconds]
            if len(recent)>=settings.sms_rate_limit:
                raise SecurityError("Rate limit exceeded")
            self.local_hits[key]=recent+[now]
            return
        try:
            ok=await self.redis.eval(self.LUA,1,"rl:"+key,now,settings.sms_rate_window_seconds,
                                     settings.sms_rate_limit,secrets.token_hex(16))
        except Exception as exc:
            if settings.app_env=="production":
                raise SecurityError("Rate limiter unavailable; request blocked") from exc
            return
        if int(ok)!=1:
            raise SecurityError("Rate limit exceeded")

class BudgetGuard:
    LUA="""
    local current=tonumber(redis.call('GET',KEYS[1]) or '0')
    if current+tonumber(ARGV[1])>tonumber(ARGV[2]) then return 0 end
    current=current+tonumber(ARGV[1]); redis.call('SET',KEYS[1],current,'EX',2678400); return current
    """
    def __init__(self,redis:Any|None):
        self.redis=redis

    async def reserve(self,tenant:str,parts:int)->None:
        from datetime import datetime,timezone
        if self.redis is None or settings.app_env=="test":
            return
        period=datetime.now(timezone.utc).strftime("%Y%m")
        try:
            result=await self.redis.eval(self.LUA,1,"budget:"+tenant+":"+period,
                settings.sms_cost_micropln*parts,settings.sms_monthly_budget*1000000)
        except Exception as exc:
            if settings.app_env=="production":
                raise SecurityError("Budget breaker unavailable; request blocked") from exc
            return
        if int(result)==0:
            raise SecurityError("Monthly SMS budget limit reached")

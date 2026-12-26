const API_BASE=import.meta.env.VITE_API_BASE_URL??"http://localhost:8000";

export type SendSmsResponse={
  message_id:string;thread_id:string;from:string;encoding:string;parts_count:number;status:string;
};

export class ApiClient{
  constructor(private readonly apiKey:string){}

  private async request<T>(path:string,init:RequestInit={}):Promise<T>{
    const response=await fetch(API_BASE+path,{
      ...init,
      headers:{
        Authorization:"Bearer "+this.apiKey,
        "Content-Type":"application/json",
        ...(init.headers??{}),
      },
    });
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(typeof data.detail==="string"?data.detail:"HTTP "+response.status);
    return data as T;
  }

  sendSms(to:string,body:string,purpose:"SERVICE"|"MARKETING"="SERVICE"){
    return this.request<SendSmsResponse>("/v1/sms/send",{
      method:"POST",
      headers:{"Idempotency-Key":crypto.randomUUID()},
      body:JSON.stringify({to,body,purpose,pool_strategy:"sticky"}),
    });
  }

  getMessage(id:string){
    return this.request<Record<string,unknown>>("/v1/sms/"+encodeURIComponent(id));
  }
}

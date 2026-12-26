import {UserAgent,Registerer,Inviter,Invitation,SessionState} from "sip.js";

export type VoiceToken={
  sip_wss_url:string;
  turn:{urls:string[];username:string;credential:string};
};

export class WebRtcPhone{
  private userAgent?:UserAgent;
  private registerer?:Registerer;
  private session?:Inviter|Invitation;

  async register(config:VoiceToken,identity:string,password:string):Promise<void>{
    await this.disconnect();
    const uri=UserAgent.makeURI(identity);
    if(!uri)throw new Error("Invalid SIP identity");
    this.userAgent=new UserAgent({
      uri,
      authorizationUsername:identity.split("@")[0].replace("sip:",""),
      authorizationPassword:password,
      transportOptions:{server:config.sip_wss_url},
      sessionDescriptionHandlerFactoryOptions:{
        peerConnectionConfiguration:{
          iceServers:[{
            urls:config.turn.urls,
            username:config.turn.username,
            credential:config.turn.credential,
          }],
        },
      },
    });
    await this.userAgent.start();
    this.registerer=new Registerer(this.userAgent);
    await this.registerer.register();
  }

  async call(destination:string):Promise<void>{
    if(!this.userAgent)throw new Error("Phone is not registered");
    const uri=UserAgent.makeURI(destination);
    if(!uri)throw new Error("Invalid destination");
    const call=new Inviter(this.userAgent,uri);
    this.session=call;
    call.stateChange.addListener(state=>{
      if(state===SessionState.Terminated)this.session=undefined;
    });
    await call.invite();
  }

  async hangup():Promise<void>{
    if(!this.session)return;
    if(this.session instanceof Inviter)await this.session.cancel();
    else await this.session.bye();
    this.session=undefined;
  }

  async disconnect():Promise<void>{
    await this.hangup().catch(()=>undefined);
    await this.registerer?.unregister().catch(()=>undefined);
    await this.userAgent?.stop().catch(()=>undefined);
    this.registerer=undefined;
    this.userAgent=undefined;
  }
}

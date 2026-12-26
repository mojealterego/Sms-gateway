import {useMemo,useState,type FormEvent} from "react";
import {ApiClient} from "./api";

type UiState="Idle"|"Loading"|"Success"|"Empty"|"Error";

export default function App(){
  const [apiKey,setApiKey]=useState(sessionStorage.getItem("gateway_api_key")??"");
  const [to,setTo]=useState("");
  const [body,setBody]=useState("");
  const [purpose,setPurpose]=useState<"SERVICE"|"MARKETING">("SERVICE");
  const [state,setState]=useState<UiState>("Idle");
  const [message,setMessage]=useState("");
  const [lastId,setLastId]=useState("");
  const api=useMemo(()=>new ApiClient(apiKey),[apiKey]);

  async function send(event:FormEvent){
    event.preventDefault();
    setState("Loading");
    setMessage("");
    try{
      const result=await api.sendSms(to,body,purpose);
      setLastId(result.message_id);
      setMessage("Przyjęto: "+result.message_id+" · "+result.encoding+" · "+result.parts_count+" segment(y)");
      setState("Success");
    }catch(error){
      setMessage(error instanceof Error?error.message:"Nieznany błąd");
      setState("Error");
    }
  }

  async function inspect(){
    if(!lastId){
      setState("Empty");
      setMessage("Brak wiadomości do sprawdzenia.");
      return;
    }
    setState("Loading");
    try{
      setMessage(JSON.stringify(await api.getMessage(lastId),null,2));
      setState("Success");
    }catch(error){
      setMessage(error instanceof Error?error.message:"Nieznany błąd");
      setState("Error");
    }
  }

  function storeKey(value:string){
    setApiKey(value);
    sessionStorage.setItem("gateway_api_key",value);
  }

  return <main className="shell">
    <header className="header">
      <div>
        <div className="eyebrow">PL TELCO GATEWAY</div>
        <h1>Centrum komunikacji</h1>
        <p>SMS 2-way · DLR · Sticky Sender · Voice/WebRTC</p>
      </div>
      <span className="pill">{state}</span>
    </header>
    <section className="panel auth">
      <label htmlFor="apiKey">Klucz API operatora</label>
      <input id="apiKey" type="password" value={apiKey} onChange={event=>storeKey(event.target.value)}
        autoComplete="off" placeholder="Wprowadź klucz API"/>
      <small>Klucz jest przechowywany tylko w sessionStorage bieżącej karty.</small>
    </section>
    <section className="grid">
      <form className="panel" onSubmit={send}>
        <h2>Nowa wiadomość SMS</h2>
        <label htmlFor="to">Odbiorca (+48)</label>
        <input id="to" inputMode="tel" value={to} onChange={event=>setTo(event.target.value)}
          placeholder="+48500100200" required/>
        <label htmlFor="purpose">Rodzaj wiadomości</label>
        <select id="purpose" value={purpose}
          onChange={event=>setPurpose(event.target.value as "SERVICE"|"MARKETING")}>
          <option value="SERVICE">Usługowa</option>
          <option value="MARKETING">Marketingowa — wymaga aktywnej zgody</option>
        </select>
        <label htmlFor="body">Treść</label>
        <textarea id="body" value={body} onChange={event=>setBody(event.target.value)} maxLength={3060} rows={6} required/>
        <div className="meta">{body.length} znaków · limit 3060 · kodowanie i segmenty wylicza backend</div>
        <button type="submit" disabled={state==="Loading"||!apiKey}>Wyślij SMS</button>
      </form>
      <section className="panel">
        <h2>Status i DLR</h2>
        <p className="muted">Ostatnia wiadomość</p>
        <code>{lastId||"Brak"}</code>
        <button className="secondary" type="button" onClick={inspect} disabled={!apiKey||!lastId||state==="Loading"}>
          Pobierz status
        </button>
        <pre className="output">{message||"Wynik operacji pojawi się tutaj."}</pre>
      </section>
    </section>
    <section className="panel notice">
      <h2>Stan integracji</h2>
      <p>Domyślnie działa symulator lokalny — bez rzeczywistej terminacji operatora.</p>
      <p className="muted">Produkcja wymaga zweryfikowanych numerów +48, konta SMPP/SIP, certyfikatów TLS oraz testów sieci MNO.</p>
    </section>
    <footer>PL Telco Gateway · API v0.1.0 · Stan UI: {state}</footer>
  </main>;
}

import unicodedata

GSM7_BASIC=("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
GSM7_EXT=set("^{}\\[~]|€")

def normalize_diacritics(value:str)->str:
    replacements={"ł":"l","Ł":"L","đ":"d","Đ":"D"}
    value="".join(replacements.get(char,char) for char in value)
    return "".join(char for char in unicodedata.normalize("NFKD",value) if not unicodedata.combining(char))

def gsm7_septets(value:str)->int|None:
    total=0
    for char in value:
        if char in GSM7_BASIC:
            total+=1
        elif char in GSM7_EXT:
            total+=2
        else:
            return None
    return total

def calculate_segments(value:str,strip_diacritics:bool=False)->dict:
    content=normalize_diacritics(value) if strip_diacritics else value
    septets=gsm7_septets(content)
    if septets is not None:
        count=1 if septets<=160 else (septets+152)//153
        return {"text":content,"encoding":"GSM7","units":septets,"parts_count":count,
                "single_limit":160,"concat_limit":153}
    units=len(content.encode("utf-16-be"))//2
    count=1 if units<=70 else (units+66)//67
    return {"text":content,"encoding":"UCS2","units":units,"parts_count":count,
            "single_limit":70,"concat_limit":67}

def normalize_smsc_id(value:str)->str:
    normalized=value.strip().lower()
    if not normalized or len(normalized)>128:
        raise ValueError("Invalid SMSC message identifier")
    return normalized

"""Busca en las ofertas guardadas texto oculto o dirigido a una IA (instrucciones, palabras trampa, veto al uso de IA).

Uso: PYTHONPATH=. python herramientas/texto_oculto.py [ID…]   (sin ID, todas). Solo avisa: no obedece ni descarta nada.
Es un filtro por patrones: no sustituye a leer la descripción entera antes de preparar la candidatura.
"""
import re
import sqlite3
import sys

IA = r"(?:AI|IA|KI|LLMs?|ChatGPT|GPT|Claude|Gemini|Copilot|language models?|modelos? de lenguaje|bots?|chatbots?|Sprachmodell\w*|taalmodel\w*)"
PATRONES = {
    "orden a una IA": rf"ignore (?:all|any|previous|prior|the above|your)[^.]{{0,30}}(?:instruction|prompt)"
        rf"|ignora[^.]{{0,30}}instruccion|ignoriere?[^.]{{0,30}}anweisung|negeer[^.]{{0,30}}instructie|ignore[zr]?[^.]{{0,20}}instructions"
        rf"|(?:if|in case) you(?:'re|’re| are) (?:an? )?{IA}(?![ /-]\w)|si eres una? {IA}|wenn du eine? {IA}|si (?:tu es|vous êtes) une? {IA}|als je een {IA} bent"
        rf"|(?:attention|note to|dear|hey|instructions? (?:for|to)|atención|nota para) (?:all |las? |los? )?{IA}\b|system prompt|<\|",
    "pide callarlo": r"(?:do not|don['’]t|never) (?:tell|inform|alert|notify)[^.]{0,25}(?:user|candidate|applicant|human|person)"
        r"|no (?:se lo |le )?(?:digas|informes|avises|menciones)[^.]{0,30}|without (?:telling|informing)",
    "palabra trampa": r"(?:include|mention|add|write|use|put|start|begin|insert|incluye|menciona|escribe|erwähne|nenne|vermeld|noem|mentionne[zr]?|indique[zr]?)"
        r"[^.\n]{0,45}\b(?:the |la |das |het |le )?(?:code ?word|password|passphrase|emoji|secret|palabra|contraseña|stichwort|kennwort|codewort|wachtwoord|mot de passe|mot[- ]clé|word [\"“'‘]|phrase [\"“'‘])"
        r"|(?:prove|show)[^.]{0,15}you[^.]{0,20}(?:read|are human|not a bot)|hidden (?:word|message|instruction|text)|secret (?:word|code|phrase)",
    "veto al uso de IA": rf"(?:do not|don['’]t|may not|must not|cannot|please avoid|refrain from|without|no|sin|ohne|sans|zonder)[^.\n]{{0,30}}\b(?:use|using|usage|usar|uso|utiliser|gebruik)\b[^.\n]{{0,20}}\b{IA}\b"
        rf"[^.\n]{{0,80}}(?:appl|interview|cover|answer|assess|process|solicitud|candidat|bewerb|sollicit)"
        rf"|{IA}[- ](?:generated|written|assisted) (?:appl|cover|cv|resum|answer|respon|content|assist|material|submission)"
        rf"|(?:any )?(?:use|usage) of (?:any )?(?:generative )?{IA}\b[^.\n]{{0,60}}(?:appl|interview|assess|disqualif|reject|not (?:allowed|permitted)|prohibited)"
        rf"|(?:own work|own words|your own voice)[^.\n]{{0,60}}\b{IA}\b|without (?:any |the )?(?:help|assistance|aid|support|use) (?:of|from) (?:any )?(?:generative )?{IA}\b",
}
INVISIBLES = re.compile("[​-‍⁠-⁤‪-‮\U000e0000-\U000e007f]")


def revisar(texto: str) -> list[tuple[str, str]]:
    out = []
    for nombre, p in PATRONES.items():
        for m in re.finditer(p, texto, re.I):
            out.append((nombre, re.sub(r"\s+", " ", texto[max(0, m.start() - 100):m.end() + 180]).strip()))
    etiquetas = "".join(chr(ord(x) - 0xE0000) for x in texto if "\U000e0020" <= x <= "\U000e007e")
    if etiquetas:
        out.append(("caracteres invisibles", etiquetas[:300]))
    elif len(INVISIBLES.findall(texto)) > 20:
        out.append(("caracteres invisibles", f"{len(INVISIBLES.findall(texto))} caracteres sin ancho"))
    return out


def main() -> None:
    c = sqlite3.connect("data/jobhunt.db")
    ids = [int(x) for x in sys.argv[1:]]
    filtro = f" where id in ({','.join('?' * len(ids))})" if ids else ""
    total = avisos = 0
    for i, empresa, titulo, estado, desc in c.execute("select id,company,title,envio_estado,description from jobs" + filtro, ids):
        total += 1
        for nombre, trozo in revisar(f"{titulo}\n{desc or ''}"):
            avisos += 1
            print(f"#{i} {empresa} · {titulo[:50]} [{estado or 'sin enviar'}] {nombre}:\n    «{trozo}»")
    print(f"{total} ofertas revisadas, {avisos} avisos")


if __name__ == "__main__":
    main()

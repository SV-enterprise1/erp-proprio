"""Anexos da OS: fotos, desenhos e documentos.

Os arquivos ficam no banco (o disco do servidor no Render é apagado a cada publicação). Fotos grandes são reduzidas
para 2000 px no lado maior e regravadas em JPEG, o que deixa uma foto de celular com algumas centenas de KB."""
import io
import os
import re

from erp.models import OSAnexo, db
from erp.services import almox
from erp.util import data_br, hoje

LIMITE_ARQUIVO = 10 * 1024 * 1024  # 10 MB por arquivo (depois de reduzir a foto)
LIMITE_OS = 150 * 1024 * 1024  # 150 MB por OS
LADO_MAXIMO = 2000
TIPOS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
         ".heic": "image/heic", ".pdf": "application/pdf", ".dwg": "application/acad", ".dxf": "image/vnd.dxf",
         ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         ".txt": "text/plain", ".zip": "application/zip"}
# o navegador mostra estes no próprio site; o resto é baixado
EXIBIR = {"image/jpeg", "image/png", "image/webp", "application/pdf"}


class ErroAnexo(Exception):
    pass


def _nome_seguro(nome):
    base = os.path.basename((nome or "").replace("\\", "/")).strip() or "arquivo"
    base = re.sub(r"[^\w.\- ()]", "_", base, flags=re.UNICODE)
    return base[:160]


def _reduzir_foto(conteudo, mime):
    """Foto maior que LADO_MAXIMO: reduz e regrava (JPEG; PNG com transparência continua PNG). Devolve
    (conteudo, mime, extensao). Se a imagem não abrir, devolve como veio."""
    try:
        from PIL import Image, ImageOps
        img = Image.open(io.BytesIO(conteudo))
        img = ImageOps.exif_transpose(img)  # foto do celular "deitada"
    except Exception:
        return conteudo, mime, None
    if max(img.size) <= LADO_MAXIMO and len(conteudo) <= 1_500_000:
        return conteudo, mime, None
    img.thumbnail((LADO_MAXIMO, LADO_MAXIMO))
    saida = io.BytesIO()
    if mime == "image/png" and img.mode in ("RGBA", "LA", "P"):
        img.save(saida, "PNG", optimize=True)
        return saida.getvalue(), "image/png", ".png"
    img.convert("RGB").save(saida, "JPEG", quality=82, optimize=True)
    return saida.getvalue(), "image/jpeg", ".jpg"


def anexar(o, arquivo_nome, conteudo, descricao="", autor=""):
    if o.status == "cancelada":
        raise ErroAnexo("OS cancelada não recebe anexos.")
    nome = _nome_seguro(arquivo_nome)
    ext = os.path.splitext(nome)[1].lower()
    if ext not in TIPOS:
        raise ErroAnexo(f"{nome}: tipo não aceito. Use foto (JPG, PNG), PDF, DWG/DXF, planilha, documento ou ZIP.")
    if not conteudo:
        raise ErroAnexo(f"{nome}: arquivo vazio.")
    mime = TIPOS[ext]
    if mime in ("image/jpeg", "image/png", "image/webp"):
        conteudo, mime, nova_ext = _reduzir_foto(conteudo, mime)
        if nova_ext and nova_ext != ext:
            nome = os.path.splitext(nome)[0][:150] + nova_ext
    if len(conteudo) > LIMITE_ARQUIVO:
        raise ErroAnexo(f"{nome}: passa de {LIMITE_ARQUIVO // 1024 // 1024} MB.")
    usado = db.session.query(db.func.coalesce(db.func.sum(OSAnexo.tamanho), 0)).filter(OSAnexo.os_id == o.id).scalar()
    if usado + len(conteudo) > LIMITE_OS:
        raise ErroAnexo(f"A OS {o.numero} já tem {usado // 1024 // 1024} MB em anexos; o limite é "
                        f"{LIMITE_OS // 1024 // 1024} MB.")
    a = OSAnexo(os_id=o.id, nome=nome, mime=mime, tamanho=len(conteudo), conteudo=conteudo,
                descricao=" ".join((descricao or "").split())[:200], autor=(autor or "")[:120])
    o.anexos.append(a)
    almox.registrar(o, "anexo", f"Anexo: {nome}" + (f" ({a.descricao})" if a.descricao else ""), autor)
    return a


def pode_excluir(a, usuario):
    return usuario.pode("os") or (a.autor == usuario.nome and a.criado_em is not None
                                  and data_br(a.criado_em) == hoje())


def excluir(o, a, usuario):
    if a.os_id != o.id or not pode_excluir(a, usuario):
        raise ErroAnexo("Só o supervisor apaga anexos (ou quem enviou, no mesmo dia).")
    almox.registrar(o, "anexo", f"Anexo apagado: {a.nome}", usuario.nome)
    from erp.models import OSProjeto
    for p in OSProjeto.query.filter_by(anexo_id=a.id).all():  # a leitura do projeto continua, sem o arquivo
        p.anexo_id = None
    from erp.models import CotacaoFornecedor
    for x in CotacaoFornecedor.query.filter_by(resposta_anexo_id=a.id).all():  # os preços lidos ficam
        x.resposta_anexo_id = None
    o.anexos.remove(a)
    db.session.delete(a)


def tamanho_legivel(n):
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024 / 1024:.1f} MB".replace(".", ",")

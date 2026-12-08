"""Cópia de segurança da empresa: um ZIP com todos os dados (um JSON por tabela, para restaurar ou migrar), uma
planilha para ler (OS, clientes, fornecedores, materiais, contas, compras) e, se pedir, os arquivos (anexos das OS,
fotos, certificados, XML de notas).

Senhas, chaves de API, certificado digital e os códigos dos links (tokens) não vão na cópia: quem tiver o arquivo não
consegue entrar no sistema nem usar os links. A cópia diária automática é feita pelo GitHub Actions (rotinas) e fica
guardada lá por 30 dias."""
import io
import json
import tempfile
import zipfile
from datetime import date, datetime
from decimal import Decimal

from erp.models import Empresa, agora_utc, db
from erp.util import desarmar_planilha

# colunas que nunca saem do sistema
SEGREDOS = {"senha_hash", "certificado", "certificado_senha", "csc_1", "csc_2", "asaas_chave", "client_secret",
            "credencial", "p256dh", "auth", "pluggy_item_id"}
TABELAS_FORA = {"push_inscricao", "aviso_enviado", "sequencia"}
EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf"}
PLANILHA = [("OS", "ordem_servico", ["numero", "descricao", "status", "aberta_em", "previsao", "encerrada_em", "valor_venda"]),
            ("Clientes", "cliente", ["nome", "documento", "telefone", "email", "endereco", "numero", "bairro", "municipio", "uf", "cep"]),
            ("Fornecedores", "fornecedor", ["nome", "documento", "telefone", "email"]),
            ("Materiais", "produto", ["codigo", "nome", "descricao_tecnica", "unidade", "estoque", "estoque_minimo", "custo_medio", "preco"]),
            ("Contas", "lancamento", ["tipo", "descricao", "categoria", "valor", "vencimento", "pago_em", "valor_pago", "forma", "documento"]),
            ("Compras", "compra", ["numero", "status", "criada_em", "previsao", "condicao", "nota"])]


def _segredo(nome):
    return nome in SEGREDOS or nome.endswith("token")


def _tabelas():
    """(nome da tabela, classe) de tudo que pertence a uma empresa."""
    saida = []
    for m in db.Model.registry.mappers:
        cls = m.class_
        t = cls.__table__
        if t.name in TABELAS_FORA:
            continue
        if "empresa_id" in t.c or cls is Empresa:
            saida.append((t.name, cls))
    return sorted(saida)


def _valor(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    return v


def gerar(empresa_id, arquivos=False):
    """Escreve o ZIP num arquivo temporário e devolve (arquivo aberto no início, nome, resumo)."""
    from erp.tenant import usar_empresa
    with usar_empresa(empresa_id):
        e = db.session.get(Empresa, empresa_id)
    saida = tempfile.TemporaryFile()
    resumo = {}
    nome = f"copia_{(e.nome or 'empresa').split()[0].lower()}_{agora_utc():%Y-%m-%d_%H%M}.zip"
    with usar_empresa(empresa_id), zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as z:
        planilha = {}
        for tabela, cls in _tabelas():
            t = cls.__table__
            cols = [c for c in t.columns if not _segredo(c.name)]
            binarias = [c for c in cols if isinstance(c.type, db.LargeBinary)]
            texto = [c for c in cols if c not in binarias]
            filtro = (t.c.id == empresa_id) if cls is Empresa else (t.c.empresa_id == empresa_id)
            linhas = [{c.name: _valor(v) for c, v in zip(texto, r)} for r in db.session.execute(
                db.select(*texto).where(filtro).order_by(t.c.id), execution_options={"todas_empresas": True}).all()]
            resumo[tabela] = len(linhas)
            z.writestr(f"dados/{tabela}.json", json.dumps(linhas, ensure_ascii=False, indent=0))
            planilha[tabela] = linhas
            if not (arquivos and binarias and linhas):
                continue
            mime = next((t.c[c] for c in ("mime", "arquivo_mime") if c in t.c), None)
            nome_c = next((t.c[c] for c in ("nome", "arquivo_nome") if c in t.c), None)
            ids = [l["id"] for l in linhas]
            for b in binarias:
                extra = [x for x in (mime, nome_c) if x is not None]
                for i in range(0, len(ids), 50):  # aos poucos: os arquivos podem ser grandes
                    for r in db.session.execute(db.select(t.c.id, b, *extra).where(filtro, t.c.id.in_(ids[i:i + 50])),
                                                execution_options={"todas_empresas": True}).all():
                        if not r[1]:
                            continue
                        info = dict(zip([x.name for x in extra], r[2:]))
                        nome_arq = info.get("nome") or info.get("arquivo_nome") or ""
                        ext = EXT.get(info.get("mime") or info.get("arquivo_mime") or "", "")
                        if not ext and not nome_arq:
                            ext = ".png" if b.name in ("croqui", "assinatura", "entrega_assinatura") else ".bin"
                        final = f"{r[0]}_{b.name}" + (f"_{nome_arq}" if nome_arq else ext)
                        z.writestr(f"arquivos/{tabela}/{final[:180]}", bytes(r[1]))
        z.writestr("planilha.xlsx", _planilha(planilha))
        z.writestr("manifesto.json", json.dumps({"empresa_id": empresa_id, "gerada_em": agora_utc().isoformat(),
                                                 "tabelas": resumo}, ensure_ascii=False))
        z.writestr("LEIAME.txt", (
            f"Cópia de segurança de {e.nome}, gerada em {agora_utc():%d/%m/%Y %H:%M} (UTC).\n\n"
            "planilha.xlsx: as principais tabelas para consulta.\n"
            "dados/: todas as tabelas em JSON (uma linha por registro), para restaurar ou levar para outro sistema.\n"
            + ("arquivos/: anexos das OS, fotos, certificados e demais arquivos.\n" if arquivos else
               "Arquivos (anexos, fotos, certificados) não estão nesta cópia: baixe a cópia completa no sistema.\n")
            + "\nNão vão na cópia: senhas, chaves de API, certificado digital e os códigos dos links.\n"
            + "\nRegistros por tabela:\n" + "\n".join(f"  {k}: {v}" for k, v in sorted(resumo.items()) if v)))
    saida.seek(0)
    return saida, nome, resumo


def _planilha(dados):
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    for titulo, tabela, cols in PLANILHA:
        ws = wb.create_sheet(titulo)
        ws.append(cols)
        for l in dados.get(tabela, []):
            ws.append([l.get(c) for c in cols])
    b = io.BytesIO()
    desarmar_planilha(wb).save(b)
    return b.getvalue()


def registrar_automatica(empresa_id):
    e = db.session.get(Empresa, empresa_id)
    e.backup_em = agora_utc()
    db.session.commit()


# ---------- teste de restauração ----------
SEM_SENHA = "restaurado:sem-senha"  # senha_hash não vai na cópia: quem restaurar define senhas novas


def _converter(col, v):
    """Do JSON da cópia para o tipo da coluna."""
    if v is None:
        return None
    t = col.type
    if isinstance(t, db.DateTime):
        return datetime.fromisoformat(v)
    if isinstance(t, db.Date):
        return date.fromisoformat(v[:10])
    if isinstance(t, db.Numeric):
        return Decimal(str(v))
    if isinstance(t, db.Boolean):
        return bool(v)
    return v


def _faltando(col):
    """Valor para coluna obrigatória que não está na cópia (segredos e arquivos)."""
    if isinstance(col.type, db.LargeBinary):
        return b""
    if col.name == "senha_hash":
        return SEM_SENHA
    return ""


def restaurar(arquivo_zip, url_banco="sqlite://"):
    """Restaura a cópia num banco vazio e separado (por padrão, um SQLite em memória). Devolve (engine, contagens)."""
    from sqlalchemy import create_engine, event as ev
    engine = create_engine(url_banco)
    if engine.dialect.name == "sqlite":
        ev.listen(engine, "connect", lambda c, _r: c.execute("PRAGMA foreign_keys=OFF"))
    db.metadata.create_all(engine)
    contagens = {}
    with zipfile.ZipFile(arquivo_zip) as z, engine.begin() as con:
        nomes = set(z.namelist())
        for t in db.metadata.sorted_tables:
            caminho = f"dados/{t.name}.json"
            if caminho not in nomes:
                continue
            linhas = json.loads(z.read(caminho))
            if not linhas:
                contagens[t.name] = 0
                continue
            obrigatorias = [c for c in t.columns if not c.nullable and c.name not in linhas[0]
                            and c.server_default is None and c.default is None and not c.primary_key]
            prontas = []
            for l in linhas:
                r = {k: _converter(t.c[k], v) for k, v in l.items() if k in t.c}
                for c in obrigatorias:
                    r[c.name] = _faltando(c)
                prontas.append(r)
            for i in range(0, len(prontas), 500):
                con.execute(t.insert(), prontas[i:i + 500])
            contagens[t.name] = len(prontas)
    return engine, contagens


def testar(arquivo_zip):
    """Abre a cópia, restaura num banco separado e confere: todas as tabelas presentes, quantidade de registros igual
    ao que a cópia diz ter, e nenhuma ligação quebrada (registro apontando para outro que não está na cópia).
    Devolve {"ok", "tabelas", "registros", "problemas": [...]}."""
    from sqlalchemy import func, select, text
    problemas = []
    try:
        with zipfile.ZipFile(arquivo_zip) as z:
            ruim = z.testzip()
            if ruim:
                return {"ok": False, "tabelas": 0, "registros": 0, "problemas": [f"Arquivo corrompido no ZIP: {ruim}"]}
            nomes = set(z.namelist())
            manifesto = json.loads(z.read("manifesto.json")) if "manifesto.json" in nomes else None
            esperado = (manifesto or {}).get("tabelas") or {
                n[len("dados/"):-5]: len(json.loads(z.read(n))) for n in nomes if n.startswith("dados/")}
        if hasattr(arquivo_zip, "seek"):
            arquivo_zip.seek(0)
        for t in sorted(set(esperado) - {x.name for x in db.metadata.sorted_tables}):
            problemas.append(f"Tabela {t} da cópia não existe nesta versão do sistema")
        engine, contagens = restaurar(arquivo_zip)
    except (zipfile.BadZipFile, ValueError, KeyError) as e:
        return {"ok": False, "tabelas": 0, "registros": 0, "problemas": [f"Cópia ilegível: {e}"]}
    except Exception as e:  # erro ao gravar no banco separado: a cópia não restaura
        return {"ok": False, "tabelas": 0, "registros": 0,
                "problemas": [f"Não restaurou: {type(e).__name__}: {str(e)[:300]}"]}
    nomes_esperados = {tabela for tabela, _ in _tabelas()}
    for t in sorted(nomes_esperados - set(esperado)):
        problemas.append(f"Tabela {t} não está na cópia")
    with engine.connect() as con:
        for t in db.metadata.sorted_tables:
            if t.name not in esperado:
                continue
            n = con.execute(select(func.count()).select_from(t)).scalar()
            if n != esperado[t.name]:
                problemas.append(f"{t.name}: a cópia diz {esperado[t.name]} registro(s), restaurou {n}")
        if engine.dialect.name == "sqlite":
            quebradas = {}
            for tabela, _rowid, pai, _fk in con.execute(text("PRAGMA foreign_key_check")).all():
                if pai in esperado:  # ligação para tabela que não vai na cópia (avisos, inscrições) não conta
                    quebradas[(tabela, pai)] = quebradas.get((tabela, pai), 0) + 1
            for (tabela, pai), n in sorted(quebradas.items()):
                problemas.append(f"{tabela}: {n} registro(s) apontando para {pai} que não está na cópia")
    engine.dispose()
    return {"ok": not problemas, "tabelas": len(esperado), "registros": sum(esperado.values()),
            "problemas": problemas, "com_manifesto": manifesto is not None}

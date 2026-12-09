import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from apply_branding import (  # noqa: E402
    BrandingError,
    apply,
    find_leftover_brand,
    load_branding,
    patch_config_rs,
    replace_once,
)

FIXTURE = Path(__file__).parent / "fixtures" / "config_rs_trecho.rs"


@pytest.fixture
def cfg_text():
    return FIXTURE.read_text(encoding="utf-8")


@pytest.fixture
def b_tecnico():
    return {
        "product_name": "AcessoRemoto",
        "app_name": "AcessoRemoto",
        "rendezvous_server": "id.exemplo.com.br",
        "rs_pub_key": "AAAA+bbb/CCC=",
        "hard_settings": {},
        "rules": [],
        "files": [],
    }


@pytest.fixture
def b_suporte(b_tecnico):
    return {**b_tecnico, "app_name": "AcessoRemoto-Suporte", "hard_settings": {"conn-type": "incoming"}}


@pytest.fixture
def branding_json(tmp_path):
    data = {
        "common": {
            "product_name": "AcessoRemoto",
            "rendezvous_server": "id.exemplo.com.br",
            "rs_pub_key": "AAAA+bbb/CCC=",
        },
        "variants": {
            "tecnico": {"app_name": "AcessoRemoto", "hard_settings": {}},
            "suporte": {"app_name": "AcessoRemoto-Suporte", "hard_settings": {"conn-type": "incoming"}},
        },
    }
    p = tmp_path / "branding.json"
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def test_patch_config_troca_servidor_chave_e_nome(cfg_text, b_tecnico):
    out = patch_config_rs(cfg_text, b_tecnico)
    assert '&["id.exemplo.com.br"]' in out
    assert '"AAAA+bbb/CCC="' in out
    assert 'RwLock::new("AcessoRemoto".to_owned())' in out
    assert "rs-ny.rustdesk.com" not in out and "OeVuKk5n" not in out


def test_patch_config_chave_com_caracteres_especiais(cfg_text, b_tecnico):
    b_tecnico["rs_pub_key"] = "a+b/c==\\1"
    # a barra invertida precisa sair escapada no código Rust; + / = ficam literais
    assert 'RS_PUB_KEY: &str = "a+b/c==\\\\1";' in patch_config_rs(cfg_text, b_tecnico)


def test_patch_config_falha_se_constante_mudou(cfg_text, b_tecnico):
    with pytest.raises(BrandingError, match="RS_PUB_KEY"):
        patch_config_rs(cfg_text.replace("RS_PUB_KEY", "PUB_KEY_V2"), b_tecnico)


def test_hard_settings_vazio_mantem_default(cfg_text, b_tecnico):
    out = patch_config_rs(cfg_text, b_tecnico)
    assert "pub static ref HARD_SETTINGS: RwLock<HashMap<String, String>> = Default::default();" in out


def test_hard_settings_viram_inicializacao(cfg_text, b_suporte):
    out = patch_config_rs(cfg_text, b_suporte)
    assert '("conn-type".to_owned(), "incoming".to_owned())' in out
    assert "HARD_SETTINGS: RwLock<HashMap<String, String>> = Default::default()" not in out


def test_builtin_settings_viram_inicializacao(cfg_text, b_tecnico):
    b_tecnico["builtin_settings"] = {"hide-server-settings": "Y"}
    out = patch_config_rs(cfg_text, b_tecnico)
    assert (
        'BUILTIN_SETTINGS: RwLock<HashMap<String, String>> = '
        'RwLock::new(HashMap::from([("hide-server-settings".to_owned(), "Y".to_owned())]));'
    ) in out


def test_builtin_herda_common_e_soma_variante(branding_json):
    data = json.loads(branding_json.read_text(encoding="utf-8"))
    data["common"]["builtin_settings"] = {"hide-server-settings": "Y"}
    data["variants"]["suporte"]["builtin_settings"] = {"outra": "1"}
    branding_json.write_text(json.dumps(data), encoding="utf-8")
    assert load_branding(branding_json, "suporte")["builtin_settings"] == {"hide-server-settings": "Y", "outra": "1"}
    assert load_branding(branding_json, "tecnico")["builtin_settings"] == {"hide-server-settings": "Y"}


def test_overwrite_settings_viram_inicializacao(cfg_text, b_tecnico):
    b_tecnico["overwrite_settings"] = {"approve-mode": "password"}
    out = patch_config_rs(cfg_text, b_tecnico)
    assert (
        'OVERWRITE_SETTINGS: RwLock<HashMap<String, String>> = '
        'RwLock::new(HashMap::from([("approve-mode".to_owned(), "password".to_owned())]));'
    ) in out


REAL_JSON = Path(__file__).resolve().parents[1] / "branding.json"


def _real(variant):
    data = json.loads(REAL_JSON.read_text(encoding="utf-8"))
    data["common"]["rendezvous_server"] = "id.teste"
    data["common"]["rs_pub_key"] = "chave"
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "b.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        return load_branding(p, variant)


def test_suporte_so_recebe_com_senha_fixa():
    b = _real("suporte")
    assert b["hard_settings"]["conn-type"] == "incoming"
    assert b["overwrite_settings"]["verification-method"] == "use-permanent-password"
    assert b["overwrite_settings"]["approve-mode"] == "password"


def test_suporte_nao_oculta():
    b = _real("suporte")
    todas = {**b["hard_settings"], **b["builtin_settings"], **b["overwrite_settings"]}
    assert todas.get("hide-tray", "N") != "Y"
    assert todas["allow-hide-cm"] == "N"


def test_tecnico_inicia_e_recebe():
    assert "conn-type" not in _real("tecnico")["hard_settings"]


REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_senha_fixa_minima_8_no_rust(tmp_path, variant):
    b = _real(variant)
    alvos = ["src/ipc.rs", "src/ui_interface.rs"]
    for rel in alvos:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    for rule in b["rules"]:
        if rule["path"] in alvos:
            p = tmp_path / rule["path"]
            p.write_text(replace_once(p.read_text(encoding="utf-8"), rule["find"], rule["replace"], rule["path"]), encoding="utf-8")
    for rel in alvos:
        assert "chars().count() < 8" in (tmp_path / rel).read_text(encoding="utf-8"), rel


def test_replace_once_falha_sem_ocorrencia():
    with pytest.raises(BrandingError, match="flutter/x.dart"):
        replace_once("abc", "zzz", "y", "flutter/x.dart")


def test_replace_once_troca_todas(tmp_path):
    assert replace_once("a RustDesk b RustDesk", "RustDesk", "X", "f") == "a X b X"


def test_variantes_tem_app_name_diferentes(branding_json):
    assert load_branding(branding_json, "tecnico")["app_name"] != load_branding(branding_json, "suporte")["app_name"]


def test_variante_herda_common(branding_json):
    b = load_branding(branding_json, "suporte")
    assert b["rendezvous_server"] == "id.exemplo.com.br"
    assert b["hard_settings"] == {"conn-type": "incoming"}


@pytest.mark.parametrize("nome", ["Acesso Remoto", "Acesso.Remoto", "Açesso", ""])
def test_app_name_invalido_para_instalar_e_recusado(branding_json, nome):
    data = json.loads(branding_json.read_text(encoding="utf-8"))
    data["variants"]["tecnico"]["app_name"] = nome
    branding_json.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(BrandingError, match="app_name"):
        load_branding(branding_json, "tecnico")


def test_variante_desconhecida(branding_json):
    with pytest.raises(BrandingError):
        load_branding(branding_json, "android")


def test_servidor_nao_preenchido_e_recusado(branding_json):
    data = json.loads(branding_json.read_text(encoding="utf-8"))
    data["common"]["rendezvous_server"] = "PREENCHER"
    branding_json.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(BrandingError, match="rendezvous_server"):
        load_branding(branding_json, "tecnico")


def test_find_leftover_brand_respeita_allow(tmp_path):
    (tmp_path / "a.txt").write_text("Sobre: baseado no RustDesk (AGPL)\nBem-vindo ao RustDesk\n", encoding="utf-8")
    assert find_leftover_brand(tmp_path, ["a.txt"], ["baseado no RustDesk"]) == ["a.txt:2"]


def test_apply_altera_config_regras_e_arquivos(tmp_path, cfg_text, b_tecnico):
    cfg = tmp_path / "libs/hbb_common/src/config.rs"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(cfg_text, encoding="utf-8")
    (tmp_path / "titulo.txt").write_text("Janela RustDesk", encoding="utf-8")
    (tmp_path / "branding/assets").mkdir(parents=True)
    (tmp_path / "branding/assets/icon.ico").write_bytes(b"NOVO")
    (tmp_path / "res").mkdir()
    (tmp_path / "res/icon.ico").write_bytes(b"VELHO")
    b_tecnico["rules"] = [{"path": "titulo.txt", "find": "RustDesk", "replace": "AcessoRemoto"}]
    b_tecnico["files"] = [{"from": "branding/assets/icon.ico", "to": "res/icon.ico"}]

    changed = apply(tmp_path, b_tecnico)

    assert (tmp_path / "titulo.txt").read_text(encoding="utf-8") == "Janela AcessoRemoto"
    assert (tmp_path / "res/icon.ico").read_bytes() == b"NOVO"
    assert "id.exemplo.com.br" in cfg.read_text(encoding="utf-8")
    assert set(changed) == {"libs/hbb_common/src/config.rs", "titulo.txt", "res/icon.ico"}


def test_apply_substitui_marcadores_nas_regras(tmp_path, cfg_text, b_tecnico):
    cfg = tmp_path / "libs/hbb_common/src/config.rs"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(cfg_text, encoding="utf-8")
    (tmp_path / "a.dart").write_text("Text('RustDesk ${x}') url('https://rustdesk.com')", encoding="utf-8")
    b_tecnico["site_url"] = "https://exemplo.com.br"
    b_tecnico["rules"] = [
        {"path": "a.dart", "find": "RustDesk", "replace": "@@app_name@@"},
        {"path": "a.dart", "find": "https://rustdesk.com", "replace": "@@site_url@@"},
    ]
    apply(tmp_path, b_tecnico)
    assert (tmp_path / "a.dart").read_text(encoding="utf-8") == "Text('AcessoRemoto ${x}') url('https://exemplo.com.br')"


def test_marcador_desconhecido_falha(tmp_path, cfg_text, b_tecnico):
    cfg = tmp_path / "libs/hbb_common/src/config.rs"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(cfg_text, encoding="utf-8")
    (tmp_path / "a.dart").write_text("RustDesk", encoding="utf-8")
    b_tecnico["rules"] = [{"path": "a.dart", "find": "RustDesk", "replace": "@@nao_existe@@"}]
    with pytest.raises(BrandingError, match="nao_existe"):
        apply(tmp_path, b_tecnico)


def test_apply_falha_se_regra_nao_casa(tmp_path, cfg_text, b_tecnico):
    cfg = tmp_path / "libs/hbb_common/src/config.rs"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(cfg_text, encoding="utf-8")
    (tmp_path / "titulo.txt").write_text("Janela nova", encoding="utf-8")
    b_tecnico["rules"] = [{"path": "titulo.txt", "find": "RustDesk", "replace": "X"}]
    with pytest.raises(BrandingError, match="titulo.txt"):
        apply(tmp_path, b_tecnico)


AVISO_INSTALAR = "Instale o programa para permitir o acesso remoto mesmo sem ninguém no computador."


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_aviso_de_instalar_sem_falar_em_uac(tmp_path, variant):
    b = _real(variant)
    alvos = ["src/lang/pt_BR.rs", "src/lang/pt_PT.rs", "src/lang/en.rs"]
    for rel in alvos:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    for rule in b["rules"]:
        if rule["path"] in alvos:
            p = tmp_path / rule["path"]
            p.write_text(replace_once(p.read_text(encoding="utf-8"), rule["find"], rule["replace"], rule["path"]), encoding="utf-8")
    for rel in ["src/lang/pt_BR.rs", "src/lang/pt_PT.rs"]:
        texto = (tmp_path / rel).read_text(encoding="utf-8")
        assert f'("install_tip", "{AVISO_INSTALAR}")' in texto, rel
    en = (tmp_path / "src/lang/en.rs").read_text(encoding="utf-8")
    linha = next(l for l in en.splitlines() if '"install_tip"' in l)
    assert "UAC" not in linha


def test_tela_remota_abre_ajustada_a_janela(cfg_text):
    out = patch_config_rs(cfg_text, _real("tecnico"))
    assert (
        'pub static ref DEFAULT_DISPLAY_SETTINGS: RwLock<HashMap<String, String>> = '
        'RwLock::new(HashMap::from([("view_style".to_owned(), "adaptive".to_owned())]));'
    ) in out
    # padrão, não imposição: o técnico ainda pode trocar
    assert 'OVERWRITE_DISPLAY_SETTINGS: RwLock<HashMap<String, String>> = Default::default();' in out


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_servidor_e_atualizacao_travados_nas_opcoes(cfg_text, variant):
    # Revisão final: só a constante era trocada; login ia para admin.rustdesk.com,
    # --option/--config podiam trocar o servidor e o auto-update podia instalar o RustDesk oficial.
    out = patch_config_rs(cfg_text, _real(variant))
    linha = next(l for l in out.splitlines() if "pub static ref OVERWRITE_SETTINGS:" in l)
    assert '("custom-rendezvous-server".to_owned(), "id.teste".to_owned())' in linha
    assert '("key".to_owned(), "chave".to_owned())' in linha
    assert '("allow-auto-update".to_owned(), "N".to_owned())' in linha


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_login_vai_para_o_painel_em_https(cfg_text, variant):
    # Sem api-server o programa usa http://<servidor>:21114: senha e token passariam em claro.
    out = patch_config_rs(cfg_text, _real(variant))
    linha = next(l for l in out.splitlines() if "pub static ref OVERWRITE_SETTINGS:" in l)
    assert '("api-server".to_owned(), "https://painel.tecremoto.tech".to_owned())' in linha


def test_marcador_em_settings_desconhecido_falha(cfg_text, b_tecnico):
    b = dict(b_tecnico, overwrite_settings={"x": "@@nao_existe@@"})
    with pytest.raises(BrandingError):
        patch_config_rs(cfg_text, b)


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_custom_txt_e_ignorado(tmp_path, variant):
    b = _real(variant)
    rel = "src/common.rs"
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    for rule in b["rules"]:
        if rule["path"] == rel:
            p = tmp_path / rel
            p.write_text(replace_once(p.read_text(encoding="utf-8"), rule["find"], rule["replace"], rel), encoding="utf-8")
    texto = (tmp_path / rel).read_text(encoding="utf-8")
    inicio = texto.index("pub fn load_custom_client() {")
    corpo = texto[inicio:inicio + 200]
    assert "if true {\n        return;\n    }" in corpo


def test_suporte_nao_aceita_conexao_direta_por_ip(cfg_text):
    # Etapa 3: conexão direta por IP não passa pelo hbbs e escaparia do bloqueio por conta.
    out = patch_config_rs(cfg_text, _real("suporte"))
    linha = next(l for l in out.splitlines() if "pub static ref OVERWRITE_SETTINGS:" in l)
    assert '("direct-server".to_owned(), "N".to_owned())' in linha


def test_recusa_do_servidor_nao_fica_tentando_de_novo(tmp_path):
    # Revisão da Etapa 3: o programa reconecta sozinho em qualquer "Connection Error" que não
    # tenha palavras como "offline" ou "failed"; as recusas por conta devem parar ali.
    rel = "src/client.rs"
    p = tmp_path / rel
    p.parent.mkdir(parents=True)
    p.write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    for rule in _real("tecnico")["rules"]:
        if rule["path"] == rel:
            p.write_text(replace_once(p.read_text(encoding="utf-8"), rule["find"], rule["replace"], rel), encoding="utf-8")
    texto = p.read_text(encoding="utf-8")
    funcao = texto[texto.index("pub fn check_if_retry"):texto.index("mod retry_tests")]
    assert '!text.contains("Fale com o fornecedor")' in funcao
    assert '!text.contains("Entre na sua conta")' in funcao
    # "servidor de contas indisponível" continua tentando de novo
    assert "indispon" not in funcao


ICONES_DA_MARCA = {
    "res/icon.ico",  # ícone do .exe e do instalador
    "res/tray-icon.ico",  # ícone perto do relógio
    "flutter/windows/runner/resources/app_icon.ico",  # ícone da janela
    "flutter/assets/icon.svg",  # logo dentro do programa
}


def test_marca_bancada():
    assert _real("tecnico")["app_name"] == "Bancada"
    assert _real("suporte")["app_name"] == "Bancada-Cliente"
    assert _real("tecnico")["product_name"] == "Bancada"
    assert _real("tecnico")["site_url"] == "https://tecremoto.tech"


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_icones_da_marca_trocam_os_do_rustdesk(tmp_path, variant):
    b = _real(variant)
    assert {f["to"] for f in b["files"]} == ICONES_DA_MARCA
    for f in b["files"]:
        origem = REPO / f["from"]
        assert origem.exists(), f["from"]
        # o .gitignore do RustDesk ignora *svg: o arquivo existia aqui e faltou no build
        rastreado = subprocess.run(["git", "ls-files", "--error-unmatch", f["from"]], cwd=REPO, capture_output=True)
        assert rastreado.returncode == 0, f"{f['from']} não está no git"
        destino = REPO / f["to"]
        assert destino.exists(), f"{f['to']} não existe no código: o RustDesk mudou o caminho?"
        assert origem.read_bytes() != destino.read_bytes(), f"{f['to']} ainda é o do RustDesk"
        if f["to"].endswith(".ico"):
            assert origem.read_bytes()[:4] == b"\x00\x00\x01\x00", f"{f['from']} não é .ico"


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_instalador_nao_se_apresenta_como_rustdesk(tmp_path, variant):
    # Build 9: o .exe baixado é o empacotador (libs/portable) e mostrava "RustDesk" nas propriedades.
    b = _real(variant)
    rel = "libs/portable/Cargo.toml"
    p = tmp_path / rel
    p.parent.mkdir(parents=True)
    p.write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    for rule in b["rules"]:
        if rule["path"] == rel:
            novo = rule["replace"].replace("@@app_name@@", b["app_name"]).replace("@@product_name@@", b["product_name"])
            p.write_text(replace_once(p.read_text(encoding="utf-8"), rule["find"], novo, rel), encoding="utf-8")
    texto = p.read_text(encoding="utf-8")
    assert f'ProductName = "{b["app_name"]}"' in texto
    assert f'FileDescription = "{b["app_name"]}"' in texto
    assert "Purslane Tech Pte. Ltd. All rights reserved" not in texto
    assert rel in b["check_paths"]
    assert find_leftover_brand(tmp_path, [rel], b["allow"]) == []


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_trocar_de_lado_escondido(variant):
    # O cliente atendido não tem login, então a troca de lado é sempre recusada pelo servidor.
    assert _real(variant)["builtin_settings"]["hide-toolbar-switch-sides"] == "Y"
    consts = (REPO / "flutter/lib/consts.dart").read_text(encoding="utf-8")
    assert 'kOptionHideToolbarSwitchSides = "hide-toolbar-switch-sides"' in consts
    toolbar = (REPO / "flutter/lib/common/widgets/toolbar.dart").read_text(encoding="utf-8")
    assert "mainGetBuildinOption(key: kOptionHideToolbarSwitchSides) != 'Y'" in toolbar


def test_login_derrubado_mostra_o_motivo(tmp_path):
    # Ao abrir, se o login deixou de valer (entrou em outro PC ou foi desligado), o programa
    # saía da conta calado. Agora mostra o texto que o painel manda em "error".
    rel = "flutter/lib/models/user_model.dart"
    p = tmp_path / rel
    p.parent.mkdir(parents=True)
    p.write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    for rule in _real("tecnico")["rules"]:
        if rule["path"] == rel:
            p.write_text(replace_once(p.read_text(encoding="utf-8"), rule["find"], rule["replace"], rel), encoding="utf-8")
    texto = p.read_text(encoding="utf-8")
    funcao = texto[texto.index("void refreshCurrentUser"):texto.index("static Map<String, dynamic>? getLocalUserInfo")]
    ramo = funcao[funcao.index("if (status == 401 || status == 400) {"):]
    ramo = ramo[:ramo.index("return;")]
    assert "reset(resetOther: status == 401);" in ramo
    assert "if (status == 401) _avisarSessaoEncerrada(response);" in ramo
    aviso = texto[texto.index("void _avisarSessaoEncerrada(http.Response response)"):]
    aviso = aviso[:aviso.index("\n  }\n")]
    assert "['error']" in aviso and "CustomAlertDialog(" in aviso
    assert "dialogButton('OK', onPressed: close)" in aviso


def _aplicado(tmp_path, rel, variant="tecnico"):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text((REPO / rel).read_text(encoding="utf-8"), encoding="utf-8")
    for rule in _real(variant)["rules"]:
        if rule["path"] == rel:
            find = rule["find"].replace("@@site_url@@", "https://tecremoto.tech")
            repl = rule["replace"].replace("@@site_url@@", "https://tecremoto.tech")
            p.write_text(replace_once(p.read_text(encoding="utf-8"), find, repl, rel), encoding="utf-8")
    return p.read_text(encoding="utf-8")


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_tela_inicial_diz_desenvolvido_por_anderson(tmp_path, variant):
    texto = _aplicado(tmp_path, "flutter/lib/common.dart", variant)
    funcao = texto[texto.index("Widget loadPowered"):texto.index("const _kDefaultLogoAsset")]
    assert "'Desenvolvido por Anderson Pereira'" in funcao
    assert "powered_by_me" not in funcao
    assert "launchUrl(Uri.parse('https://tecremoto.tech'))" in funcao


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_tela_sobre_e_do_bancada_e_mantem_creditos_da_licenca(tmp_path, variant):
    # AGPL-3.0: a versão modificada avisa que foi modificada e mantém autoria e licença.
    texto = _aplicado(tmp_path, "flutter/lib/desktop/pages/desktop_setting_page.dart", variant)
    assert "_Card(title: 'Sobre o Bancada'" in texto
    assert "translate('About RustDesk')" not in texto
    assert "a partir do RustDesk, com modificações" in texto
    assert "https://github.com/Andersonrato/acessoremoto" in texto
    assert "Purslane Tech Pte. Ltd." + chr(92) + "n$license" in texto


@pytest.mark.parametrize("variant", ["tecnico", "suporte"])
def test_instalacao_renomeia_rustdesk_exe_para_o_nome_da_marca(tmp_path, variant):
    # O instalador leva o programa como rustdesk.exe. A instalação copiava a pasta para
    # Arquivos de Programas e depois procurava <app_name>.exe, que não existia
    # ("O Windows não pode encontrar ...\Bancada-Cliente.exe"). A atualização já renomeava.
    texto = _aplicado(tmp_path, "src/platform/windows.rs", variant)
    corpo = texto[texto.index("pub fn install_me"):texto.index("pub fn run_after_install")]
    assert "{copy_exe}\n{rename_exe}\nreg add {subkey} /f\n" in corpo
    assert "rename_exe = rename_exe_cmd(&src_exe, &path)?," in corpo

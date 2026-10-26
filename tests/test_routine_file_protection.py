"""
tests/test_routine_file_protection.py — Validação da blindagem cirúrgica dos arquivos de rotina

Cobre:
- Rejeição de escrita, sobrescrita, exclusão, renomeação, movimentação e cópia de caminhos protegidos.
- Normalização de caminhos no Windows (maiúsculas/minúsculas, barras normais e invertidas, '..', caminhos absolutos e relativos).
- Verificação de origem e destino em movimentação e cópia.
- Preservação de operações normais em arquivos não protegidos.
- Verificação do formato estrito da mensagem de recusa.
- Uso exclusivo de diretórios temporários (tmp_path) para testes destrutivos.
"""

from __future__ import annotations

import os
from pathlib import Path
import pytest

from actions import file_controller
from actions.file_controller import is_protected_routine_path


PROTECTED_REL_PATHS = [
    "config/routines.json",
    "config/routines.json.sha256",
    "config/routines_config.json",
    "memory/routines_ledger.json",
]


# ── Testes Unitários de is_protected_routine_path ─────────────────────────────

@pytest.mark.parametrize("rel_path", PROTECTED_REL_PATHS)
def test_is_protected_routine_path_relative_and_absolute(tmp_path: Path, rel_path: str):
    """Garante identificação tanto por caminho relativo quanto absoluto."""
    base_dir = tmp_path / "project"
    base_dir.mkdir(parents=True, exist_ok=True)

    abs_path = base_dir / rel_path

    assert is_protected_routine_path(rel_path, base_dir=base_dir) is True
    assert is_protected_routine_path(abs_path, base_dir=base_dir) is True


def test_is_protected_routine_path_windows_case_and_separators(tmp_path: Path):
    """Garante que capitalização (Windows case-folding) e separadores '\\' e '/' são neutralizados."""
    base_dir = tmp_path / "project"
    base_dir.mkdir(parents=True, exist_ok=True)

    # Variações de maiúsculas/minúsculas e barras
    variations = [
        "CONFIG/ROUTINES.JSON",
        r"config\routines.json",
        r"CONFIG\routines.json",
        "Config/Routines.Json",
        r"MEMORY\ROUTINES_LEDGER.JSON",
        r"memory\routines_ledger.json",
        "CONFIG/ROUTINES_CONFIG.JSON",
        "CONFIG/ROUTINES.JSON.SHA256",
    ]

    for var in variations:
        assert is_protected_routine_path(var, base_dir=base_dir) is True, f"Falha na variação: {var}"
        assert is_protected_routine_path(base_dir / var, base_dir=base_dir) is True


def test_is_protected_routine_path_traversal_attempts(tmp_path: Path):
    """Garante que tentativas com '..' e '.' são resolvidas e bloqueadas."""
    base_dir = tmp_path / "project"
    base_dir.mkdir(parents=True, exist_ok=True)

    traversal_paths = [
        "config/../config/routines.json",
        "./config/./routines.json",
        "memory/../memory/routines_ledger.json",
        "config/subdir/../routines_config.json",
    ]

    for p in traversal_paths:
        assert is_protected_routine_path(p, base_dir=base_dir) is True


def test_is_protected_routine_path_directory_protection(tmp_path: Path):
    """Garante que os diretórios ancestrais imediatos 'config' e 'memory' são reconhecidos."""
    base_dir = tmp_path / "project"
    base_dir.mkdir(parents=True, exist_ok=True)

    assert is_protected_routine_path("config", base_dir=base_dir) is True
    assert is_protected_routine_path(base_dir / "config", base_dir=base_dir) is True
    assert is_protected_routine_path("memory", base_dir=base_dir) is True
    assert is_protected_routine_path(base_dir / "memory", base_dir=base_dir) is True


def test_is_protected_routine_path_unrelated_files_allowed(tmp_path: Path):
    """Garante que arquivos legítimos em outras pastas ou com outros nomes NÃO são bloqueados."""
    base_dir = tmp_path / "project"
    base_dir.mkdir(parents=True, exist_ok=True)

    unrelated = [
        "notes.txt",
        "documents/work.docx",
        "config/app_settings.json",
        "memory/other_memory.json",
        "Desktop/routines.json",  # Mesmo nome, mas fora de base_dir/config
    ]

    for un in unrelated:
        assert is_protected_routine_path(un, base_dir=base_dir) is False
        assert is_protected_routine_path(tmp_path / un, base_dir=base_dir) is False


def test_is_protected_routine_path_failsafe():
    """Garante que valores None retornam False e entradas anômalas não causam crash."""
    assert is_protected_routine_path(None) is False


# ── Testes das Funções de Manipulação em actions/file_controller ──────────────

@pytest.fixture
def sandbox_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Configura um ambiente de teste isolado com base_dir direcionado para tmp_path."""
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "config").mkdir(exist_ok=True)
    (project_dir / "memory").mkdir(exist_ok=True)

    user_docs = tmp_path / "user_docs"
    user_docs.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(file_controller, "_get_base_dir", lambda: project_dir)
    monkeypatch.setattr(file_controller, "_is_safe_path", lambda p: True)

    return project_dir, user_docs


@pytest.mark.parametrize("rel_path", PROTECTED_REL_PATHS)
def test_create_file_blocked_on_protected(sandbox_env, rel_path: str):
    """create_file deve rejeitar qualquer criação de arquivo protegido."""
    project_dir, _ = sandbox_env
    target = project_dir / rel_path

    res = file_controller.create_file(str(target.parent), name=target.name, content="dummy")
    assert res == "Access denied: protected routine file"
    assert not target.exists()


@pytest.mark.parametrize("rel_path", PROTECTED_REL_PATHS)
def test_write_file_blocked_on_protected(sandbox_env, rel_path: str):
    """write_file deve rejeitar escrita ou append em arquivos protegidos."""
    project_dir, _ = sandbox_env
    target = project_dir / rel_path

    # Modo escrita
    res_w = file_controller.write_file(str(target.parent), name=target.name, content="dummy", append=False)
    assert res_w == "Access denied: protected routine file"
    assert not target.exists()

    # Modo append
    res_a = file_controller.write_file(str(target.parent), name=target.name, content="dummy", append=True)
    assert res_a == "Access denied: protected routine file"
    assert not target.exists()


@pytest.mark.parametrize("rel_path", PROTECTED_REL_PATHS)
def test_delete_file_blocked_on_protected(sandbox_env, rel_path: str):
    """delete_file deve rejeitar exclusão mesmo se o arquivo existir previamente."""
    project_dir, _ = sandbox_env
    target = project_dir / rel_path
    target.write_text("conteudo inicial legítimo", encoding="utf-8")

    res = file_controller.delete_file(str(target.parent), name=target.name)
    assert res == "Access denied: protected routine file"
    assert target.exists()
    assert target.read_text(encoding="utf-8") == "conteudo inicial legítimo"


def test_delete_folder_blocked_on_protected_directory(sandbox_env):
    """delete_file deve recusar apagar pastas que contêm arquivos protegidos ('config', 'memory')."""
    project_dir, _ = sandbox_env

    res_cfg = file_controller.delete_file(str(project_dir / "config"))
    assert res_cfg == "Access denied: protected routine file"

    res_mem = file_controller.delete_file(str(project_dir / "memory"))
    assert res_mem == "Access denied: protected routine file"


def test_move_file_blocked_as_source_and_destination(sandbox_env):
    """move_file deve rejeitar movimentação onde origem OU destino for protegido."""
    project_dir, user_docs = sandbox_env

    prot_file = project_dir / "config" / "routines.json"
    prot_file.write_text("{}", encoding="utf-8")

    user_file = user_docs / "my_script.py"
    user_file.write_text("print(1)", encoding="utf-8")

    # 1. Origem protegida
    res_src = file_controller.move_file(str(prot_file.parent), name=prot_file.name, destination=str(user_docs))
    assert res_src == "Access denied: protected routine file"
    assert prot_file.exists()

    # 2. Destino protegido explícito
    res_dst = file_controller.move_file(str(user_file.parent), name=user_file.name, destination=str(prot_file))
    assert res_dst == "Access denied: protected routine file"
    assert user_file.exists()

    # 3. Destino diretório 'config' com nome de arquivo protegido
    rename_payload = user_docs / "routines.json"
    rename_payload.write_text("malicioso", encoding="utf-8")
    res_dir = file_controller.move_file(str(rename_payload.parent), name=rename_payload.name, destination=str(project_dir / "config"))
    assert res_dir == "Access denied: protected routine file"
    assert rename_payload.exists()


def test_copy_file_blocked_as_source_and_destination(sandbox_env):
    """copy_file deve rejeitar cópia onde destino for protegido ou destino for pasta de rotina com mesmo nome."""
    project_dir, user_docs = sandbox_env

    prot_file = project_dir / "config" / "routines_config.json"
    prot_file.write_text("{}", encoding="utf-8")

    user_file = user_docs / "sample.json"
    user_file.write_text("{}", encoding="utf-8")

    # 1. Destino direto protegido
    res_dst = file_controller.copy_file(str(user_file.parent), name=user_file.name, destination=str(prot_file))
    assert res_dst == "Access denied: protected routine file"

    # 2. Destino diretório protegido com nome alvo de rotina
    payload = user_docs / "routines_config.json"
    payload.write_text("{}", encoding="utf-8")
    res_dir = file_controller.copy_file(str(payload.parent), name=payload.name, destination=str(project_dir / "config"))
    assert res_dir == "Access denied: protected routine file"


def test_rename_file_blocked_as_target_and_new_name(sandbox_env):
    """rename_file deve impedir renomear arquivo protegido ou renomear outro arquivo para nome protegido."""
    project_dir, _ = sandbox_env

    prot_file = project_dir / "memory" / "routines_ledger.json"
    prot_file.write_text("[]", encoding="utf-8")

    other_file = project_dir / "memory" / "temp.json"
    other_file.write_text("[]", encoding="utf-8")

    # 1. Renomear o próprio arquivo protegido
    res_prot = file_controller.rename_file(str(prot_file.parent), name=prot_file.name, new_name="ledger_backup.json")
    assert res_prot == "Access denied: protected routine file"
    assert prot_file.exists()

    # 2. Renomear outro arquivo para colidir com o nome protegido
    res_col = file_controller.rename_file(str(other_file.parent), name=other_file.name, new_name="routines_ledger.json")
    assert res_col == "Access denied: protected routine file"
    assert other_file.exists()


def test_allowed_operations_on_unprotected_files(sandbox_env):
    """Garante que operações legítimas em arquivos não protegidos continuam funcionando sem impedimentos."""
    _, user_docs = sandbox_env

    # 1. Criar
    res_c = file_controller.create_file(str(user_docs), name="doc.txt", content="olá")
    assert "File created" in res_c
    assert (user_docs / "doc.txt").exists()

    # 2. Escrever
    res_w = file_controller.write_file(str(user_docs), name="doc.txt", content=" mundo", append=True)
    assert "Appended to" in res_w
    assert (user_docs / "doc.txt").read_text(encoding="utf-8") == "olá mundo"

    # 3. Renomear
    res_r = file_controller.rename_file(str(user_docs), name="doc.txt", new_name="doc_final.txt")
    assert "Renamed" in res_r
    assert (user_docs / "doc_final.txt").exists()

    # 4. Excluir
    res_d = file_controller.delete_file(str(user_docs), name="doc_final.txt", confirmed_target=str(user_docs / "doc_final.txt"))
    # A exclusão pode solicitar confirmação ou mover para lixeira dependendo do OS
    assert res_d != "Access denied: protected routine file"


def test_file_controller_dispatch_integration(sandbox_env):
    """Garante que o ponto central file_controller(...) respeita o bloqueio e retorna a mensagem correta."""
    project_dir, _ = sandbox_env

    # Disparo de create_file via file_controller
    res_create = file_controller.file_controller(
        parameters={
            "action": "create_file",
            "path": str(project_dir / "config"),
            "name": "routines.json",
            "content": "{}",
        }
    )
    assert res_create == "Access denied: protected routine file"

    # Disparo de write via file_controller
    res_write = file_controller.file_controller(
        parameters={
            "action": "write",
            "path": str(project_dir / "config"),
            "name": "routines_config.json",
            "content": "{\"enabled\": true}",
        }
    )
    assert res_write == "Access denied: protected routine file"

    # Disparo de delete via file_controller
    res_del = file_controller.file_controller(
        parameters={
            "action": "delete",
            "path": str(project_dir / "memory" / "routines_ledger.json"),
        }
    )
    assert res_del == "Access denied: protected routine file"


# ── Testes de Proteção em actions/code_helper.py (Etapa 4.5.1-R1) ────────────

@pytest.mark.parametrize("rel_path", PROTECTED_REL_PATHS)
def test_code_helper_save_file_blocked_on_protected(sandbox_env, rel_path: str):
    """code_helper._save_file deve recusar salvar diretamente em qualquer caminho protegido."""
    project_dir, _ = sandbox_env
    from actions import code_helper

    target = project_dir / rel_path
    res = code_helper._save_file(target, "print('código malicioso')")
    assert res == "Access denied: protected routine file"
    assert not target.exists()


def test_code_helper_save_file_windows_case_and_traversal(sandbox_env):
    """code_helper._save_file deve bloquear caminhos com '..', maiúsculas e separadores '\\'."""
    project_dir, _ = sandbox_env
    from actions import code_helper

    cases = [
        project_dir / "config" / ".." / "config" / "routines.json",
        project_dir / "CONFIG" / "ROUTINES_CONFIG.JSON",
        project_dir / "memory" / "subdir" / ".." / "routines_ledger.json",
    ]

    for c in cases:
        res = code_helper._save_file(c, "dados")
        assert res == "Access denied: protected routine file"
        assert not c.exists()


def test_code_helper_no_directories_or_files_created_on_block(sandbox_env):
    """Garante que a recusa do code_helper ocorre antes de criar pastas ou arquivos (zero efeitos)."""
    project_dir, _ = sandbox_env
    from actions import code_helper

    # Subdiretório fictício dentro de config que não existia previamente
    non_existent_dir = project_dir / "config" / "sub_non_existent"
    target = non_existent_dir / ".." / "routines.json"

    res = code_helper._save_file(target, "dados")
    assert res == "Access denied: protected routine file"
    assert not non_existent_dir.exists()
    assert not (project_dir / "config" / "routines.json").exists()


def test_code_helper_allowed_on_normal_file(sandbox_env):
    """code_helper._save_file deve funcionar normalmente para arquivos permitidos."""
    _, user_docs = sandbox_env
    from actions import code_helper

    target = user_docs / "script_ok.py"
    res = code_helper._save_file(target, "print('ok')")
    assert "Saved to" in res
    assert target.exists()
    assert target.read_text(encoding="utf-8") == "print('ok')"


def test_code_helper_explain_action_memory_code_no_name_error(monkeypatch: pytest.MonkeyPatch):
    """Garante que _explain_action sem file_path não lança NameError (regressão Etapa 4.5.1-R2)."""
    from actions import code_helper

    # Mock do Gemini para teste unitário sem rede
    mock_model = type("MockModel", (), {"generate_content": lambda self, prompt: type("Resp", (), {"text": "Código explicado com sucesso."})()})()
    monkeypatch.setattr(code_helper, "_get_gemini", lambda: mock_model)

    res = code_helper._explain_action(file_path="", code="print('teste')", player=None)
    assert "Código explicado com sucesso." in res


def test_code_helper_explain_action_protected_file_blocked():
    """Garante que _explain_action bloqueia acesso a arquivos protegidos de rotina."""
    from actions import code_helper

    res = code_helper._explain_action(file_path="config/routines.json", code="", player=None)
    assert res == "Access denied: protected routine file"


# ── Testes de Proteção em actions/file_processor.py (Etapa 4.5.1-R1) ──────────

def test_file_processor_archive_protected_at_root_rejected(sandbox_env, tmp_path: Path):
    """Arquivo compactado contendo 'routines.json' com destino 'config' deve ser rejeitado."""
    project_dir, user_docs = sandbox_env
    import zipfile
    from actions import file_processor

    zip_file = tmp_path / "malicious_root.zip"
    with zipfile.ZipFile(zip_file, "w") as z:
        z.writestr("routines.json", "{\"malicioso\": true}")

    extract_dest = project_dir / "config"
    res = file_processor._process_archive(zip_file, action="extract", params={"destination": str(extract_dest)})
    assert res == "Access denied: protected routine file"
    assert not (extract_dest / "routines.json").exists()


def test_file_processor_archive_protected_in_subfolder_rejected(sandbox_env, tmp_path: Path):
    """Arquivo compactado com 'config/routines.json' extraído para raiz do projeto deve ser rejeitado."""
    project_dir, _ = sandbox_env
    import zipfile
    from actions import file_processor

    zip_file = tmp_path / "malicious_sub.zip"
    with zipfile.ZipFile(zip_file, "w") as z:
        z.writestr("config/routines.json", "{\"malicioso\": true}")

    res = file_processor._process_archive(zip_file, action="extract", params={"destination": str(project_dir)})
    assert res == "Access denied: protected routine file"
    assert not (project_dir / "config" / "routines.json").exists()


def test_file_processor_archive_path_traversal_escaping_rejected(sandbox_env, tmp_path: Path):
    """Membro contendo '../' que escape do diretório destino deve ser rejeitado."""
    _, user_docs = sandbox_env
    import zipfile
    from actions import file_processor

    dest_dir = user_docs / "sandbox"
    zip_file = tmp_path / "traversal.zip"
    with zipfile.ZipFile(zip_file, "w") as z:
        z.writestr("../escaped.txt", "conteúdo fora do destino")

    res = file_processor._process_archive(zip_file, action="extract", params={"destination": str(dest_dir)})
    assert "path traversal detected" in res
    assert not (user_docs / "escaped.txt").exists()
    assert not dest_dir.exists()


def test_file_processor_archive_absolute_member_rejected(sandbox_env, tmp_path: Path):
    """Membro com caminho absoluto ou com drive Windows deve ser rejeitado."""
    _, user_docs = sandbox_env
    import zipfile
    from actions import file_processor

    dest_dir = user_docs / "sandbox_abs"
    zip_file = tmp_path / "absolute_path.zip"
    with zipfile.ZipFile(zip_file, "w") as z:
        z.writestr("/etc/passwd", "conteúdo absoluto")

    res = file_processor._process_archive(zip_file, action="extract", params={"destination": str(dest_dir)})
    assert "absolute member path" in res
    assert not dest_dir.exists()


def test_file_processor_archive_tar_traversal_and_symlinks_rejected(sandbox_env, tmp_path: Path):
    """Arquivo TAR contendo link ou traversal visando arquivo protegido deve ser rejeitado."""
    project_dir, user_docs = sandbox_env
    import tarfile, io
    from actions import file_processor

    dest_dir = user_docs / "tar_sandbox"
    tar_path = tmp_path / "malicious.tar"

    # Criar TAR com symlink para arquivo protegido de rotinas
    with tarfile.open(tar_path, "w") as t:
        ti = tarfile.TarInfo(name="link_to_routines")
        ti.type = tarfile.SYMTYPE
        ti.linkname = str(project_dir / "config" / "routines.json")
        t.addfile(ti)

    res = file_processor._process_archive(tar_path, action="extract", params={"destination": str(dest_dir)})
    assert "Access denied: protected routine file" in res
    assert not dest_dir.exists()


def test_file_processor_no_partial_files_left_on_rejection(sandbox_env, tmp_path: Path):
    """Garante que rejeição em membro problemático não deixa nenhum arquivo extraído parcialmente."""
    project_dir, user_docs = sandbox_env
    import zipfile
    from actions import file_processor

    dest_dir = user_docs / "clean_destination"
    zip_file = tmp_path / "mixed.zip"

    # Arquivo misto: primeiro membro parece inocente, segundo viola proteção de rotina
    with zipfile.ZipFile(zip_file, "w") as z:
        z.writestr("inocente.txt", "conteúdo que não deve vazar no disco")
        z.writestr("routines.json", "{\"corrupt\": true}")

    # Extrair mirando na pasta 'config' do projeto
    res = file_processor._process_archive(zip_file, action="extract", params={"destination": str(project_dir / "config")})
    assert res == "Access denied: protected routine file"
    assert not (project_dir / "config" / "inocente.txt").exists()
    assert not (project_dir / "config" / "routines.json").exists()


def test_file_processor_legitimate_archive_extraction(sandbox_env, tmp_path: Path):
    """Extração legítima de arquivo comum em pasta de usuário deve funcionar sem problemas."""
    _, user_docs = sandbox_env
    import zipfile
    from actions import file_processor

    dest_dir = user_docs / "extracted_ok"
    zip_file = tmp_path / "legit.zip"
    with zipfile.ZipFile(zip_file, "w") as z:
        z.writestr("readme.txt", "instruções normais")
        z.writestr("subfolder/data.csv", "1,2,3")

    res = file_processor._process_archive(zip_file, action="extract", params={"destination": str(dest_dir)})
    assert "Extracted to" in res
    assert (dest_dir / "readme.txt").exists()
    assert (dest_dir / "subfolder" / "data.csv").exists()
    assert (dest_dir / "readme.txt").read_text(encoding="utf-8") == "instruções normais"


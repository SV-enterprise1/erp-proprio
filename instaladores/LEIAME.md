# Instaladores do ERP

## Windows (`windows/erp.nsi`)
Instalador pequeno (NSIS) que cria o atalho "ERP" na área de trabalho e no menu Iniciar. O atalho abre o ERP no
Edge (ou Chrome) em modo aplicativo, com perfil próprio em `%LOCALAPPDATA%\ERP\perfil`. Não pede administrador;
desinstala por "Adicionar ou remover programas".

Gerar de novo (Linux, com `apt install nsis`):

    cd instaladores/windows && makensis erp.nsi && mv ERP-instalador.exe ../../erp/static/app/

O arquivo publicado fica em `erp/static/app/ERP-instalador.exe` e é baixado pela tela "Instalar o app".

# Instaladores do ERP

## Windows (`windows/erp.nsi`)
Instalador pequeno (NSIS) que cria o atalho "ERP" na área de trabalho e no menu Iniciar. O atalho abre o ERP no
Edge (ou Chrome) em modo aplicativo, com perfil próprio em `%LOCALAPPDATA%\ERP\perfil`. Não pede administrador;
desinstala por "Adicionar ou remover programas".

Gerar de novo (Linux, com `apt install nsis`):

    cd instaladores/windows && makensis erp.nsi && mv ERP-instalador.exe ../../erp/static/app/

O arquivo publicado fica em `erp/static/app/ERP-instalador.exe` e é baixado pela tela "Instalar o app".

## Android (`android/`)
App Trusted Web Activity: abre o ERP pelo Chrome do aparelho, em tela cheia (câmera, notificações e leitor de código
funcionam como no site). O site confirma o app em `/.well-known/assetlinks.json` (erp/views/app.py), pela impressão
digital SHA-256 da chave de assinatura.

A chave (`erp-android.jks`) e a senha **não ficam no repositório**: estão com o dono da empresa. Sem a mesma chave,
uma versão nova não instala por cima da antiga (é preciso desinstalar).

Gerar de novo (precisa do Android SDK 35 e do Gradle 8.10):

    cd instaladores/android
    export ERP_KEYSTORE=/caminho/erp-android.jks ERP_KEYSTORE_SENHA=... ERP_KEY_ALIAS=erp
    gradle assembleRelease
    cp app/build/outputs/apk/release/app-release.apk ../../erp/static/app/ERP.apk

Ao mudar o app, aumente `versionCode` em `app/build.gradle`.

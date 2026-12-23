# Herizon Linux · Manual en español

Antes de instalar, haz una copia de seguridad. En Chat, usa Manual para consultar la ayuda sin conexión. Revisa los permisos antes de autorizar cambios.

## Keyboard · Xfce

Teclado
Abra los ajustes del teclado. En Distribución, desactive Usar valores predeterminados del sistema si hace falta, añada una distribución y pruébela. Para chino, japonés o coreano puede necesitar además un método de entrada.

Idioma del sistema
Este selector solo cambia la guía. Durante la instalación, elija la región y el teclado en las pantallas del instalador. Algunas traducciones del sistema y de las aplicaciones requieren paquetes adicionales.

En un sistema instalado, escriba locale -a en Terminal para ver los idiomas disponibles. Una persona administradora puede elegir uno, por ejemplo:
sudo update-locale LANG=es_ES.UTF-8
Cierre sesión y vuelva a entrar. Algunas aplicaciones y métodos de entrada requieren sus propios paquetes y ajustes.

La sesión en vivo puede perder los cambios al reiniciar. Su cuenta no tiene privilegios de administración; instale el sistema y use una cuenta administradora para instalar paquetes.

## Herizon Search

En Settings → Native search scope… elige Restricted. Revisa Roots y Exclusions y confirma con Apply as owner.

## Uso diario

Abre Manual en Chat, elige Español y busca una palabra. Pulsa Intro para pasar a la siguiente coincidencia.

Busca tus archivos en Thunar. Abre los documentos de Word con Writer y guarda una copia antes de editarlos.

Haz una copia de seguridad antes de actualizar. Revisa cada solicitud de permisos y cancélala si no reconoces la operación.

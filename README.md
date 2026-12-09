[**Русский**](README.md) · [English](README.en.md)

<p align="center"><img src="assets/amnezia-control-banner.png" alt="Amnezia Control" width="1000"></p>

# Amnezia Control

Панель управления **WireGuard и AmneziaWG на вашем VPS**: подключения, клиенты, сроки, квоты, трафик, QR, резервные копии и перенос на другой сервер. Интерфейс и установщик поддерживают русский и английский. WARP — дополнительная включаемая возможность.

## Установка

Ubuntu 22.04/24.04/26.04 или Debian 12/13, root, доступный TUN и публичный IP. Откройте нужные UDP-порты у хостера. Прочитайте скрипт перед запуском.

Команды ниже выполняйте на сервере от имени `root`. Если вы вошли под обычным пользователем, сначала получите root-сеанс командой `sudo -i` или `su -`.
Если на минимальном Debian отсутствует `curl`, выполните `apt-get update && apt-get install -y curl ca-certificates`.

```bash
curl -fsSL https://raw.githubusercontent.com/dagmagnat/amnezia-control/main/scripts/install.sh -o /tmp/ac-install.sh
bash /tmp/ac-install.sh
```

Установщик предложит язык, логин, пароль, порт и адрес панели. Исходники первоначальной установки загружаются из main; обновление установленной панели использует стабильные релизы.

## Установка Beta

AS Beta добавляет выборочные профили WireGuard и AmneziaWG. Установщик поддерживает чистую установку и предлагает обновить существующую стабильную панель. При переходе он создаёт резервную копию и сохраняет клиентов и настройки.

```bash
curl -fsSL https://raw.githubusercontent.com/dagmagnat/amnezia-control/beta/scripts/install-beta.sh -o /tmp/ac-install-beta.sh
bash /tmp/ac-install-beta.sh
```

[Инструкция по проверке](https://github.com/dagmagnat/amnezia-control/blob/beta/docs/AS-BETA.md) · [Настройка AZ на OpenWrt](https://github.com/dagmagnat/amnezia-control/blob/beta/docs/OPENWRT-AZ.md).

## Обновление

Для перехода со старого updater один раз скачайте новый:

```bash
curl -fsSL https://raw.githubusercontent.com/dagmagnat/amnezia-control/main/scripts/update.sh -o /tmp/ac-update.sh
bash /tmp/ac-update.sh
```

Последующие обновления:

```bash
bash /opt/amnezia-control/scripts/update.sh
# Конкретный опубликованный релиз
bash /opt/amnezia-control/scripts/update.sh --version v0.7.3
```

Updater скачивает последний стабильный релиз и проверяет SHA-256 **до остановки панели**. При ошибке загрузки или суммы обновление не начинается. Затем сохраняются исходники и проверенная копия состояния; при ошибке обновления выполняется попытка отката. Сумма из того же GitHub-релиза не является независимой цифровой подписью. `--source ПАПКА` оставлен для проверенной локальной сборки.

## Основные команды

```bash
bash /opt/amnezia-control/scripts/status.sh
systemctl status amnezia-control
journalctl -u amnezia-control -n 80 --no-pager
bash /opt/amnezia-control/scripts/reset-password.sh
bash /opt/amnezia-control/scripts/backup.sh
```

## Как работает и переносится

Панель управляет локальными VPN-интерфейсами. Общий Endpoint задаёт адрес входа, а не выход в интернет. DNS для выдаваемых конфигураций настраивается отдельно; после изменения нужен повторный импорт на устройствах. WARP меняет выход только выбранных VPN-подключений, а не доступ к самому VPS.

Для переноса: «Настройки → Копии → Скачать копию», затем восстановление на пустой новой установке. Копия содержит приватные ключи. Сертификат и регистрацию WARP на новом сервере оформляйте отдельно. Старые Endpoint с явным IP потребуется заменить.

## Удаление

```bash
bash /opt/amnezia-control/scripts/uninstall.sh
```

Перед удалением сохраните копию вне VPS.

[Подробное руководство](GUIDE.ru.md) · [История версий](RELEASE-HISTORY.ru.md) · [Релизы](https://github.com/dagmagnat/amnezia-control/releases) · [WARP](docs/WARP-RU.md)

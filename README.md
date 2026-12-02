# Дневник настроения 2.0

## Файлы

| Путь | Назначение |
| --- | --- |
| `server/server.py` | HTTP API, регистрация, вход, серверные сессии, чат и назначение роли |
| `server/schema.sql` | SQLite: пользователи, сессии, сообщения, активность и результаты |
| `server/schema_sqlserver.sql` | Та же модель данных для SQL Server |
| `server/migrate_to_sqlserver.py` | Перенос SQLite с проверкой каждой перенесённой строки |
| `app/src/main/assets/index.html` | Интерфейс, стили, опрос, настройки, поддержка и админ-панель |
| `app/src/main/java/ru/kyrsovaya/mood/MainActivity.kt` | Android WebView |
| `app/src/main/AndroidManifest.xml`, `app/src/debug/AndroidManifest.xml` | Настройки Android и сети |
| `app/src/debug/res/xml/local_network.xml` | Локальный HTTP для эмулятора только в debug-сборке |
| `app/src/main/res/values/styles.xml`, `app/src/main/res/drawable/ic_mood.xml` | Тема, адрес сервера для release и значок |
| `build.gradle.kts`, `settings.gradle.kts`, `app/build.gradle.kts`, `gradlew*`, `gradle/wrapper/` | Сборка Android Studio и Gradle Wrapper |

## Запуск на Windows

1. Установить Python 3.11 или новее. В PowerShell из папки проекта запустить `py -3 server/server.py` и оставить окно открытым. Сервер слушает только локальный адрес. База появится по пути `server/mood.sqlite3`.
2. Для проверки в браузере открыть `http://127.0.0.1:8080/`. Для Android открыть папку проекта в Android Studio, выбрать Pixel 7 и нажать Run для конфигурации app. Debug-сборка обращается к тому же серверу через адрес эмулятора 10.0.2.2. Вариант с готовым APK устанавливается перетаскиванием файла на экран эмулятора. Если Android сообщает о несовместимой подписи, используй сборку из Android Studio с той же подписью, что и предыдущая установка.
3. Создать аккаунт и пройти опрос. Оценка, тема и заметка сохраняются в новом аккаунте. Данные 1.3 из локального WebView автоматически не переносятся.
4. Для доступа сотрудника сначала зарегистрировать отдельный логин. Во втором PowerShell выполнить `py -3 server/server.py --grant-admin LOGIN` с фактическим логином. В аккаунте сотрудника отправить в «Поддержку» ровно `5051`. Вкладка «Админ» появится посередине. Команда не публикуется в чате. Для отзыва роли использовать `--revoke-admin LOGIN`.

Для доступа со смартфонов вне эмулятора настрой HTTPS-прокси перед локальным сервером, передай серверу `--https-origin https://your-domain.example` и тот же адрес укажи в ресурсе `server_url` release-сборки. Прокси должен сохранять исходный Host. В этом режиме cookie помечается Secure.

## Перенос существующей SQLite на SQL Server

1. Останови Python-сервер и сделай резервную копию существующего `server/mood.sqlite3`. Установи ODBC Driver 18 и создай отдельную пустую базу `BOTKIO` в SQL Server. Учётной записи, выполняющей импорт, нужны права на создание таблиц в `dbo` и на запись в них. Для подключения приложения укажи учётную запись с доступом к этим таблицам и схемой `dbo` по умолчанию.
2. Установи драйвер Python тем же интерпретатором, которым запускаешь сервер:

   ```powershell
   py -3 -m pip install -r .\server\requirements-sqlserver.txt
   ```

3. В текущем PowerShell задай строку подключения. Пример для локального SQL Server Express с аутентификацией Windows:

   ```powershell
   $env:BOTKIO_SQLSERVER = 'Driver={ODBC Driver 18 for SQL Server};Server=localhost\SQLEXPRESS;Database=BOTKIO;Trusted_Connection=yes;Encrypt=yes;TrustServerCertificate=yes;'
   ```

   Замени имя экземпляра на установленное у тебя. `TrustServerCertificate=yes` рассчитан на локальную установку с самоподписанным сертификатом. При удалённом подключении используй доверенный серверный сертификат. Строку подключения храни вне репозитория.

4. Из папки проекта выполни:

   ```powershell
   py -3 .\server\migrate_to_sqlserver.py --source .\server\mood.sqlite3
   ```

   Импорт копирует все десять таблиц, сохраняя исходные идентификаторы, хеши, сессии, оценки, заметки, сообщения и настройки. Нужна пустая база назначения. Импорт сверяет содержимое каждой таблицы перед фиксацией изменений. При ошибке изменения откатываются. Файл SQLite остаётся исходной копией.

5. После сообщения об успешном переносе в том же окне выполни `py -3 .\server\server.py`. При заданном `BOTKIO_SQLSERVER` сервер использует SQL Server. Проверь вход под существующим логином и открой историю. Настройки Android менять не нужно.

Без `BOTKIO_SQLSERVER` сервер использует SQLite. Аргумент `--db ПУТЬ` явно выбирает SQLite. После переноса используй один источник данных, чтобы новые записи сохранялись в выбранной базе.

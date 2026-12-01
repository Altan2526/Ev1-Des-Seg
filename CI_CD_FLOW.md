# Flujo CI/CD Seguro y Despliegue Continuo (DevSecOps) — ERP Seguridad LTDA (Módulo RRHH)

Este documento describe la arquitectura, controles de seguridad y pasos operativos para replicar el pipeline de Integración Continua (CI), puerta de seguridad estática (SAST) con SonarCloud y Despliegue Continuo (CD) hacia Render del Módulo de Recursos Humanos.

---

## 1. Arquitectura General del Pipeline

El ciclo de vida del código aplica **Defensa en Profundidad** con aislamiento estricto entre ambientes de prueba y producción:

1. **Desarrollo en Ramas Secundarias (`EV1DS-XX-*`):** Ningún integrante realiza `push` directo a `main`. Cada tarea se desarrolla en ramas vinculadas a tickets de Jira (`EV1DS`) mediante *Smart Commits*.
2. **Pull Request hacia `main` → CI + Security Gate (`.github/workflows/ci-security-gate.yml`):**
   * Ejecuta `python manage.py check` y la suite de pruebas (`coverage run manage.py test`) sobre una **base de datos SQLite efímera**, sin conectar ni exponer la base de datos productiva en **Supabase PostgreSQL**.
   * Genera claves criptográficas efímeras en memoria (`secrets.token_hex(32)`) para `DJANGO_SECRET_KEY` y `API_ACCESS_TOKEN`.
   * Instala dependencias mediante paquetes binarios precompilados verificados por hash SHA-256 (`pip install --require-hashes --only-binary=:all: -r requirements-ci.txt`).
   * Ejecuta análisis estático **SAST** con **SonarCloud** (`sonar.qualitygate.wait=true`), bloqueando el Pull Request si el *Quality Gate* falla o detecta vulnerabilidades, *Security Hotspots* sin revisar o riesgos en dependencias.
3. **Protección de Rama `main` (*Branch Protection Rules*):**
   * Exige al menos **1 aprobación de revisión por pares** (*Pull Request Review*).
   * Exige que los checks **`Security Gate (Tests + SonarCloud SAST)`** y **`SonarCloud Code Analysis`** finalicen en verde antes de habilitar el botón *Merge*.
   * Impide el *bypass* de reglas incluso para administradores del repositorio.
4. **Fusión en `main` → Despliegue Continuo (`.github/workflows/cd-deploy-render.yml`):**
   * El despliegue automático directo por commit en **Render** está desactivado (`Auto-Deploy: Off`).
   * Al fusionarse un Pull Request aprobado en `main`, GitHub Actions dispara de forma segura el **Render Deploy Hook** almacenado como secreto cifrado (`secrets.RENDER_DEPLOY_HOOK_URL`).

---

## 2. Gestión de Secretos y Variables de Entorno

Ninguna credencial, clave de cifrado o URL privada se versiona en el repositorio:

| Plataforma | Variable / Secreto | Propósito |
| :--- | :--- | :--- |
| **GitHub Secrets** | `SONAR_TOKEN` | Autenticación del escáner SAST contra SonarCloud. |
| **GitHub Secrets** | `RENDER_DEPLOY_HOOK_URL` | Webhook privado para disparar despliegues en Render tras aprobar el Security Gate. |
| **Render Environment** | `DJANGO_SECRET_KEY` | Clave criptográfica de sesiones y firmas CSRF en producción. |
| **Render Environment** | `DATABASE_URL` | Cadena de conexión TLS/SSL (`sslmode=require`) hacia Supabase PostgreSQL. |
| **Render Environment** | `API_ACCESS_TOKEN` | Token Bearer para autenticación en endpoints `/rrhh/api/*`. |
| **Render Environment** | `DJANGO_DEBUG` / `DJANGO_USE_HTTPS` | Endurecimiento productivo (`False` y `True` respectivamente). |

---

## 3. Pasos para Replicar el Flujo desde Cero

### Paso 1: Configurar el proyecto en SonarCloud
1. Vincular el repositorio en [sonarcloud.io](https://sonarcloud.io) y registrar `sonar.projectKey` y `sonar.organization` en `sonar-project.properties`.
2. En **Administration → Analysis Method**, desactivar **Automatic Analysis** (`Off`) y seleccionar **With GitHub Actions**.
3. Generar un token en **My Account → Security** y guardarlo en GitHub (**Settings → Secrets and variables → Actions**) como `SONAR_TOKEN`.

### Paso 2: Configurar el despliegue controlado en Render
1. En **Render → Settings → Deploy**, cambiar **Auto-Deploy** a **`Off`**.
2. Copiar la URL de **Deploy Hook** y guardarla en GitHub Secrets como `RENDER_DEPLOY_HOOK_URL`.

### Paso 3: Activar Branch Protection Rules en GitHub
1. Ir a **Settings → Branches → Add branch protection rule** con patrón `main`.
2. Activar **Require a pull request before merging** (`1` aprobación).
3. Activar **Require status checks to pass before merging** y marcar **`Security Gate (Tests + SonarCloud SAST)`** y **`SonarCloud Code Analysis`**.
4. Activar **Do not allow bypassing the above settings**.

### Paso 4: Flujo diario de desarrollo seguro
```bash
# 1. Crear rama secundaria desde main actualizado
git checkout main && git pull origin main
git checkout -b EV1DS-XX-descripcion-tarea

# 2. Validar localmente antes de subir
python manage.py check
python manage.py test

# 3. Subir cambios con Smart Commit vinculado a Jira
git add .
git commit -m "EV1DS-XX #comment Descripción del avance"
git push -u origin HEAD

# 4. Abrir Pull Request -> Aprobar SonarCloud Quality Gate -> Revisión de par -> Merge -> CD automático
```

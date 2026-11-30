# openroi-llm

Motor de gateway para LLM: abierto y compatible con LiteLLM. Es un proyecto de Sistemas Openb SpA.

## Estado

**Base del proyecto en borrador, en revisión.** Todavía no hay código ni specs.

- [`docs/Constitution.md`](docs/Constitution.md): reglas del proyecto. Borrador 0.1; todavía no rige.
- [`docs/Architecture.md`](docs/Architecture.md): módulos tentativos, decisiones tomadas (sección 4) y decisiones pendientes (sección 5).
- [`docs/specs/README.md`](docs/specs/README.md): índice de specs, vacío.
- [`PAD_AGENT_GUIDE.md`](PAD_AGENT_GUIDE.md): el método de trabajo, PAD (Portable Agentic Development).

## Qué busca

- **Un motor chico.** Un proceso, sin base de datos y con pocas dependencias. No se apoya en otro gateway ni en bibliotecas de traducción: habla HTTP directo con cada proveedor.
- **Extensión por llamada.** Puntos de extensión tipados, donde cada paso declara si falla abierto o cerrado. Está pensado para quien trae su propio plano de control.
- **Aislamiento entre tenants.** Por diseño, y verificado con una suite de conformidad pública.
- **Uso exacto.** Conteo de tokens, incluido el caché, y un evento por llamada que lleva solo metadatos.
- **Compatibilidad con LiteLLM.** En la API de cliente, en la configuración y en los nombres de modelo.

## Regla mientras dure la revisión

Hasta que la Constitución esté aprobada, nadie escribe código en este repositorio, sea persona o agente.

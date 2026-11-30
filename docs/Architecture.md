# Arquitectura del sistema — openroi-llm

Describe módulos, contratos, flujos críticos y el registro de decisiones estructurales (ADR). Antes de cualquier cambio que afecte la estructura del sistema, el agente DEBE leer este archivo.

**Borrador 0.1 · 2026-11-30. En revisión.** Los ADR de la sección 4 son decisiones ya tomadas. Las secciones 1 a 3 son tentativas: cada módulo y cada contrato se fija con su primera spec. La sección 5 lista lo que falta decidir.

## 1. Módulos principales

`openroi-llm` es un motor de gateway para LLM: abierto y compatible con LiteLLM (ADR-001). En su primera fase es un motor para quien trae su propio plano de control (ADR-005). OpenROI, de Openb, es su primer consumidor previsto.

Regla de dependencia: las flechas van hacia `core/`, nunca desde `core/` hacia afuera.

| Módulo tentativo | Responsabilidad | Depende de |
|---|---|---|
| `core/` | Tipos de la llamada, contexto, puntos de extensión y evento. Sin dependencias externas | — |
| `providers/` | Adaptadores por formato: OpenAI (paso directo), Anthropic y Gemini. Interfaz pública de adaptador | `core/`, cliente HTTP |
| `router/` | Plan de intentos, reintentos, fallbacks y balanceo. Salud por credencial y por tenant | `core/` |
| `usage/` | Normalización del uso a contadores disjuntos, con el bloque crudo del proveedor | `core/` |
| `config/` | Carga y recarga. Lector de un subconjunto de `litellm_config.yaml` | `core/` |
| `server/` | API compatible con OpenAI, tabla de errores, cabeceras de atribución | Todos los anteriores, servidor ASGI |

Fuera del núcleo, como paquetes aparte:

| Paquete | Qué es | Decisión |
|---|---|---|
| Suite de conformidad y grabaciones del cable | Pruebas de aislamiento, conteo de uso y fallas declaradas, contra cualquier gateway compatible con OpenAI. Es el primer trabajo | ADR-006 |
| Enmascaramiento | Reconocedores y restauración, sin producto base. Se conecta por los puntos de extensión | ADR-004 |
| Compatibilidad con los hooks de LiteLLM | Adaptador de los callbacks con firma de `CustomLogger` | ADR-007 |

## 2. Contratos clave

Ninguno está definido todavía. Cada uno se fija en su spec.

### 2.1 API de cliente

Compatible con OpenAI: `/v1/chat/completions` (con streaming y herramientas), `/v1/embeddings` y `/v1/models`. Los modelos se nombran con prefijo de proveedor, `proveedor/modelo` (ADR-007). Los errores llevan un `error.code` propio y estable, y una marca de reintentable.

### 2.2 Puntos de extensión

Autenticación, antes de la llamada, despliegue elegido, después de la llamada, error y stream. Cada paso declara si falla abierto o cerrado y su presupuesto de tiempo (Constitución §1.13). Por aquí se conectan el plano de control de cada producto y el enmascaramiento.

### 2.3 Interfaz de adaptador de proveedor

Pública (ADR-003). Cuando el formato del cliente es el del proveedor, el adaptador reenvía la llamada y solo lee el uso. Se traduce únicamente cuando los formatos difieren (ADR-002).

### 2.4 Evento por llamada

Un evento versionado por llamada, hacia un destino que configura el operador. Solo metadatos (Constitución §1.8).

### 2.5 Configuración

Lee un subconjunto documentado de `litellm_config.yaml`: la lista de modelos, los parámetros del enrutador y las referencias a variables de entorno (ADR-007).

### 2.6 Biblioteca de Python

Por considerar (ADR-007 y sección 5, P-7).

## 3. Flujos críticos

1. **Llamada sin streaming.** Autenticación → pasos previos → plan de intentos → proveedor → pasos posteriores → evento.
2. **Llamada con streaming.** Igual. El bloque de uso se pide siempre al proveedor. El evento sale al cerrar el flujo, en toda salida: fin normal, error, cancelación o desconexión del cliente.
3. **Falla del proveedor.** Se clasifica el error, se reintenta o se pasa al siguiente intento, y se anota la salud de esa credencial para ese tenant.
4. **Recarga de configuración.** Sin cortar las llamadas en curso.

El presupuesto de latencia de cada flujo está por fijar (sección 5, P-8).

## 4. Registro de decisiones (ADR)

- **ADR-001 [2026-11-30] Proyecto propio y abierto.** `openroi-llm` se desarrolla en un repositorio propio, como motor abierto, compatible con LiteLLM y flexible a las necesidades de quien lo adopte. OpenROI, de Openb, es el primer consumidor previsto. Adoptar el motor es decisión de cada producto.
- **ADR-002 [2026-11-30] Sin producto base.** El motor no depende de otro gateway, de bibliotecas de traducción ni de los SDK de los proveedores: habla HTTP directo. Razón: un motor que quiere servir a la comunidad no puede depender de otro producto, y el uso exacto, las fallas declaradas y las pocas dependencias exigen controlar el cable. Consecuencias: adaptadores propios por formato, paso directo cuando el formato coincide, un modelo interno único para traducir (P-6) y grabaciones del cable como referencia. Costo aceptado: la mantención continua de los formatos.
- **ADR-003 [2026-11-30] Interfaz de adaptador pública.** Terceros pueden publicar adaptadores fuera del repositorio. El proyecto no los mantiene ni depende de ellos.
- **ADR-004 [2026-11-30] El enmascaramiento no es parte del núcleo.** Es un paquete aparte, sin producto base, con adaptadores opcionales para herramientas existentes como Presidio. Se conecta por los puntos de extensión.
- **ADR-005 [2026-11-30] Alcance de la primera fase: motor para quien trae su propio plano de control.** Servidor, enrutador, puntos de extensión y evento. En la primera fase no hay claves virtuales, presupuestos ni consola: exigen base de datos, y otros gateways abiertos ya los ofrecen. Se revisa al cerrar la primera fase.
- **ADR-006 [2026-11-30] Primer trabajo: suite de conformidad y grabaciones del cable, como paquete aparte.** Corre contra cualquier gateway compatible con OpenAI. Es la prueba de aceptación del motor (Constitución §1.17).
- **ADR-007 [2026-11-30] Alcance de la compatibilidad con LiteLLM.** Entran la API de cliente, un subconjunto documentado de `litellm_config.yaml` y los nombres de modelo con prefijo de proveedor. Los hooks con la firma de `CustomLogger` se admiten solo como adaptador fuera del núcleo. Un SDK de Python con la interfaz de `litellm.completion()` queda por considerar (P-7).
- **ADR-008 [2026-11-30] Repositorio en GitHub: `Openb-Spa/openroi-llm`.** La organización y el nombre quedan fijados. La licencia sigue pendiente (P-1).

## 5. Decisiones pendientes

No son ADR todavía.

| # | Tema | Propuesta |
|---|---|---|
| P-1 | Licencia del proyecto | Apache 2.0, por confirmar |
| P-2 | Contrato de extensión por llamada, y adaptador de compatibilidad con los hooks de LiteLLM | Contrato propio; el adaptador, fuera del núcleo |
| P-3 | Esquema del evento por llamada | Propio y genérico |
| P-4 | Idioma del repositorio | El de la Constitución §2 |
| P-5 | Dependencias base: servidor ASGI, cliente HTTP, YAML, validación | Un ADR por cada una, en la fase Plan |
| P-6 | Modelo interno único para traducir entre formatos | Decidir con el primer adaptador que traduce |
| P-7 | SDK de Python compatible con LiteLLM: si entra, con qué alcance y en qué fase | Diseñar el núcleo como biblioteca, con el servidor como capa encima, para no cerrar esa puerta |
| P-8 | Presupuesto de sobrecarga del motor (p95) | Sin propuesta todavía |
| P-9 | Versión mínima de Python: 3.12 o 3.11 | 3.12 |
| P-10 | `/v1/completions` en la primera fase | Sin propuesta todavía |
| P-11 | Dónde viven los paquetes aparte: en este repositorio o en repositorios propios | Sin propuesta todavía |
| P-12 | Catálogo de precios | No: el motor no valoriza |
| P-13 | Enmascaramiento: identificadores con que parte | RUT, CUIT, CPF y RFC |

## 6. Anexo — componentes y licencias

Ninguna dependencia aprobada todavía.

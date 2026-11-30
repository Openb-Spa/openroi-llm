# Constitución del proyecto — openroi-llm

Este documento contiene las reglas inviolables del proyecto. Cualquier agente —humano o artificial— DEBE leerlo antes de tomar una decisión que modifique código. Las palabras MUST / NEVER siguen RFC 2119. Una tarea que obligue a violar una cláusula se detiene y se escala al humano.

**Borrador 0.1 · 2026-11-30 · Responsable: Gerente General de Sistemas Openb SpA (Pablo Álvarez). En revisión: todavía no rige.** Mientras no esté aprobado vale una sola regla: nadie escribe código en este repositorio, sea persona o agente. Al aprobarse pasa a ser la versión 1.0.
Cambiar este archivo requiere PR aprobado por el Gerente General.

## 1. Principios inviolables

**Proceso**

1. NEVER modificar `main` directamente. Todo cambio entra por PR desde una rama `feat/`, `fix/` o `refactor/`, con aprobación humana registrada.
2. MUST ejecutar la suite de pruebas completa antes de declarar una tarea terminada. Si no existen pruebas para lo afectado, se crean primero.
3. NEVER borrar archivos ni specs sin confirmación explícita de una persona. Las specs se archivan, no se borran (PAD §7).

**Dependencias y procedencia**

4. **Sin producto base.** NEVER depender, en ejecución, de otro gateway, de una biblioteca de traducción entre proveedores ni de los SDK de los proveedores. El motor habla HTTP directo con cada proveedor (ADR-002).
5. El núcleo usa solo infraestructura genérica: un servidor ASGI, un cliente HTTP y lo mínimo más. NEVER agregar una dependencia sin un ADR en `/docs/Architecture.md`. La dependencia se aprueba en un commit separado, anterior al que la usa.
6. NEVER depender de productos cerrados de Openb, como OpenROI. La dependencia va en un solo sentido: esos productos consumen el motor.
7. **Procedencia.** NEVER copiar código de otro proyecto sin un ADR que registre origen, licencia y atribución. NEVER código bajo licencia comercial o no permisiva. Otros proyectos se pueden leer como referencia.

**Datos y secretos**

8. **Solo metadatos.** NEVER escribir prompts, respuestas ni contenido de herramientas en logs, trazas, métricas, mensajes de error ni eventos, en ningún nivel de log.
9. NEVER exponer secretos en código, configuración versionada, logs, eventos ni respuestas del agente. La clave de proveedor llega por llamada, desde un punto de extensión.
10. NEVER tomar credenciales ni destino del proveedor del cuerpo de la solicitud del cliente.
11. NEVER enviar telemetría hacia afuera. El motor no llama a ningún servicio que el operador no haya configurado.

**Aislamiento**

12. **Aislamiento por tenant.** NEVER estado compartido entre tenants en el camino de la llamada. Credenciales, salud, pausas, límites y cachés llevan tenant y credencial en su clave.

**Comportamiento del motor**

13. Cada punto de extensión MUST declarar si falla abierto o cerrado y su presupuesto de tiempo. NEVER un paso falla abierto sin que quede en el evento de la llamada.
14. NEVER exigir base de datos, consola ni servicio externo para arrancar el núcleo.
15. MUST publicar y medir el presupuesto de sobrecarga del motor (p95), con todos los pasos activos. El número lo fija un ADR.
16. El núcleo NEVER enmascara ni interpreta el contenido. El enmascaramiento es un paquete aparte que se conecta por los puntos de extensión (ADR-004).

**Verificación**

17. MUST pasar la suite de conformidad antes de fusionar un cambio en el camino de la llamada: aislamiento entre tenants, conteo de uso y fallas declaradas.
18. NEVER probar con datos reales de clientes ni de producción. Las pruebas usan grabaciones del cable hechas con prompt sintético, y datos sintéticos.

**Publicación y gobierno**

19. NEVER publicar un artefacto (paquete, imagen) sin ADR. MUST mantener el lock con hashes, las actions fijadas por SHA y las etiquetas firmadas.
20. Todo cambio en `/docs/` o en los adaptadores raíz MUST llevar la aprobación de un mantenedor de Openb. Es el complemento que PAD §10.2 pide para un repositorio que recibe contribuciones de terceros.

## 2. Convenciones obligatorias

- **Lenguaje:** Python 3.12 o superior.
- **Linter / formatter:** `ruff` (lint y format), configurado en `pyproject.toml`. `mypy --strict` en todo el paquete.
- **Pruebas:** `pytest`. Cobertura mínima: 80 % en el núcleo.
- **Grabaciones del cable:** viven en `tests/fixtures/recorded/`. Cada una anota proveedor, modelo, fecha y caso. Antes de entrar al repositorio se revisa que no traigan claves, cabeceras de autenticación ni texto que no sea sintético.
- **Idioma:** identificadores y comentarios de código en inglés. Specs y ADR en español. README, guía de uso y mensajes de error en español e inglés.
- **Commits:** formato PAD `[NNN-slug] verbo imperativo qué cambió`, con lista de archivos por tipo (código, tests, docs). Un commit por paso del plan.
- **Contratos versionados:** los puntos de extensión, la interfaz de adaptador y el evento por llamada llevan número de versión. Un cambio incompatible sube la versión mayor y exige ADR.

## 3. Restricciones políticas

- **Licencia del proyecto:** por decidir (Architecture §5, P-1).
- **Terceros:** NEVER incorporar componentes con licencia copyleft fuerte (GPL/AGPL) en lo distribuible. Las licencias de las dependencias se listan en `Architecture.md` §6.
- **Datos personales:** el repositorio NEVER contiene datos personales reales, ni en pruebas ni en ejemplos.
- **Repositorio público:** NEVER subir secretos, datos de ambientes de Openb ni documentos internos.
- **Seguridad:** antes de la primera versión etiquetada MUST existir `SECURITY.md` con un canal de reporte.
- **Despliegue:** el proyecto no opera ambientes. Cada producto que adopte el motor lo decide por su cuenta.
- **Auditoría:** cada cambio de comportamiento observable se registra en el PR con su spec actualizada (commit acoplado, PAD §5).

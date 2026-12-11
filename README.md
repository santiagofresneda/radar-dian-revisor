# Radar DIAN: revisor

Revisa con un navegador sin pantalla si el agendador de la DIAN tiene citas de
Videoatención > Devoluciones para vehículos eléctricos o híbridos en Medellín, y
le pasa el resultado al Worker del radar, que es el que avisa en el teléfono.

- Recorre la página como una persona: Agendar cita > Persona Natural >
  Videoatención > Devoluciones. Nunca llena el formulario, nunca toca el código
  de seguridad y nunca reserva.
- Corre cada 5 minutos de 6:00 a. m. a 8:00 p. m. (Bogotá). GitHub suele arrancar
  unos minutos tarde.
- Necesita dos secretos del repositorio (Settings > Secrets and variables >
  Actions): `RADAR_DIRECCION` y `RADAR_CODIGO`. Los dos salen de la app del radar.
- GitHub pausa los workflows programados de un repo público tras 60 días sin
  actividad. Si pasa, se vuelve a activar en la pestaña Actions.

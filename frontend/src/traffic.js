export const DIRECTIONS = ['NORTH', 'EAST', 'SOUTH', 'WEST'];
export const VEHICLES = {
  EMPLOYEE_VEHICLE: 'Employee',
  FORKLIFT: 'Forklift',
  TRUCK: 'Truck',
  EMERGENCY: 'Emergency',
};
export const VEHICLE_TYPES = Object.keys(VEHICLES);
export const MODES = ['AUTOMATIC', 'MANUAL', 'EMERGENCY', 'DEGRADED'];
export const PHASES = {
  NORTH_SOUTH: 'North / South',
  EAST_WEST: 'East / West',
};

export function phaseFor(direction) {
  return direction === 'NORTH' || direction === 'SOUTH' ? 'NORTH_SOUTH' : 'EAST_WEST';
}

export function label(value) {
  return value?.replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, (letter) => letter.toUpperCase()) ?? '—';
}

export function queueTotal(queue) {
  return Object.values(queue ?? {}).reduce((total, count) => total + count, 0);
}

export function countdown(snapshot, now) {
  if (!snapshot?.deadline || snapshot.pending_command) return null;
  if (snapshot.mode === 'DEGRADED' && !snapshot.recovery_in_progress) return null;
  const deadline = Date.parse(snapshot.deadline);
  return Number.isFinite(deadline) ? Math.max(0, (deadline - now) / 1000) : null;
}

export function telemetryEvent(junctionId, { kind, vehicleId, vehicleType, direction, sequence }, uuid = () => crypto.randomUUID()) {
  const sequenceNo = Number(sequence);
  if (!vehicleId.trim() || sequence === '' || !Number.isSafeInteger(sequenceNo) || sequenceNo < 0) {
    throw new Error('Enter a vehicle ID and a nonnegative whole sequence number.');
  }
  return {
    junction_id: Number(junctionId),
    event_id: uuid(),
    event_type: kind,
    vehicle_id: vehicleId.trim(),
    vehicle_type: vehicleType,
    direction,
    sequence_no: sequenceNo,
    timestamp: new Date().toISOString(),
  };
}

export function stressEvents(junctionId, uuid = () => crypto.randomUUID()) {
  const batch = uuid();
  return [
    ['NORTH', 'TRUCK'],
    ['EAST', 'FORKLIFT'],
    ['SOUTH', 'EMPLOYEE_VEHICLE'],
    ['WEST', 'EMERGENCY'],
    ['NORTH', 'FORKLIFT'],
  ].map(([direction, vehicleType], index) => telemetryEvent(junctionId, {
    kind: 'VEHICLE_ARRIVED', vehicleId: `stress-${batch}-${index + 1}`,
    vehicleType, direction, sequence: 0,
  }, uuid));
}

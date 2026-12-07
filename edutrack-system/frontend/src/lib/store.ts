type Listener = () => void;

const collectionListeners = new Map<string, Set<Listener>>();

function getRaw(name: string): Record<string, any> {
  const raw = localStorage.getItem(`db_${name}`);
  return raw ? JSON.parse(raw) : {};
}

function setRaw(name: string, data: Record<string, any>) {
  localStorage.setItem(`db_${name}`, JSON.stringify(data));
  notify(name);
}

function notify(name: string) {
  collectionListeners.get(name)?.forEach(fn => fn());
}

export function getAll(col: string): any[] {
  const data = getRaw(col);
  return Object.entries(data).map(([id, doc]) => ({ id, ...doc }));
}

export function getDoc(col: string, id: string): any | null {
  const data = getRaw(col);
  return data[id] ? { id, ...data[id] } : null;
}

export function setDoc(col: string, id: string, doc: any, merge = false) {
  const data = getRaw(col);
  const { id: _, ...rest } = doc;
  if (merge && data[id]) {
    data[id] = { ...data[id], ...rest };
  } else {
    data[id] = rest;
  }
  setRaw(col, data);
}

export function addDocument(col: string, doc: any): string {
  const id = `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  setDoc(col, id, doc);
  return id;
}

export function updateDocument(col: string, id: string, fields: Record<string, any>) {
  const data = getRaw(col);
  if (!data[id]) return;
  for (const [key, value] of Object.entries(fields)) {
    if (value && typeof value === 'object' && '__increment' in value) {
      data[id][key] = (data[id][key] || 0) + value.__increment;
    } else {
      data[id][key] = value;
    }
  }
  setRaw(col, data);
}

export function deleteDocument(col: string, id: string) {
  const data = getRaw(col);
  delete data[id];
  setRaw(col, data);
}

export function clearCollection(col: string) {
  localStorage.removeItem(`db_${col}`);
  notify(col);
}

export function queryDocs(col: string, filters: Array<[string, string, any]>): any[] {
  return getAll(col).filter(doc =>
    filters.every(([field, op, value]) => {
      switch (op) {
        case '==': return doc[field] === value;
        case '!=': return doc[field] !== value;
        default: return true;
      }
    })
  );
}

export function onCollectionChange(col: string, callback: Listener): () => void {
  if (!collectionListeners.has(col)) {
    collectionListeners.set(col, new Set());
  }
  collectionListeners.get(col)!.add(callback);
  return () => { collectionListeners.get(col)?.delete(callback); };
}

export function increment(n: number) {
  return { __increment: n };
}

export function createBatch() {
  const ops: Array<() => void> = [];
  const touched = new Set<string>();

  return {
    set(col: string, id: string, doc: any, options?: { merge: boolean }) {
      ops.push(() => {
        const data = getRaw(col);
        const { id: _, ...rest } = doc;
        if (options?.merge && data[id]) {
          data[id] = { ...data[id], ...rest };
        } else {
          data[id] = rest;
        }
        localStorage.setItem(`db_${col}`, JSON.stringify(data));
        touched.add(col);
      });
    },
    delete(col: string, id: string) {
      ops.push(() => {
        const data = getRaw(col);
        delete data[id];
        localStorage.setItem(`db_${col}`, JSON.stringify(data));
        touched.add(col);
      });
    },
    commit() {
      ops.forEach(op => op());
      touched.forEach(c => notify(c));
    }
  };
}

export async function storeFile(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

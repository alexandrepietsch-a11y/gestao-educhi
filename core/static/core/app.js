/* Gestión Educhi: buscador de productos, carrito de venta, salida de material y entrada. */
(function () {
  'use strict';

  var fmt = function (n) { return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, '.'); };
  var gs = function (n) { return 'Gs. ' + fmt(n); };
  var num = function (s) { return parseInt(String(s).replace(/\D/g, ''), 10) || 0; };
  var norm = function (s) { return String(s).toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, ''); };
  var leer = function (id, defecto) {
    var el = document.getElementById(id);
    return el ? JSON.parse(el.textContent) : defecto;
  };
  var el = function (tag, clase, texto) {
    var e = document.createElement(tag);
    if (clase) e.className = clase;
    if (texto !== undefined) e.textContent = texto;
    return e;
  };

  var VARIANTES = leer('variantes-data', []);
  var porId = {};
  VARIANTES.forEach(function (v) { porId[v.id] = v; });

  function buscar(texto) {
    var partes = norm(texto).trim().split(/\s+/).filter(Boolean);
    if (!partes.length) return [];
    return VARIANTES.filter(function (v) {
      var t = norm(v.c + ' ' + v.n);
      return partes.every(function (p) { return t.indexOf(p) !== -1; });
    }).slice(0, 8);
  }

  /* Campo de búsqueda con resultados para tocar. exigirStock: no deja elegir lo que no tiene stock. */
  function buscador(input, caja, exigirStock, alElegir) {
    function pintar() {
      caja.textContent = '';
      var texto = input.value;
      if (!texto.trim()) return;
      var lista = buscar(texto);
      if (!lista.length) {
        caja.appendChild(el('div', 'nada', 'No se encontró ningún producto con ese nombre o código.'));
        return;
      }
      lista.forEach(function (v) {
        var b = el('button');
        b.type = 'button';
        var izq = el('span');
        izq.appendChild(el('span', 'fuerte', v.n));
        izq.appendChild(el('span', 'chico gris', ' · ' + v.c));
        b.appendChild(izq);
        var sinStock = exigirStock && v.s <= 0;
        b.appendChild(el('span', 'chico nowrap', sinStock ? 'Sin stock' : 'Stock: ' + v.s));
        b.disabled = sinStock;
        b.addEventListener('click', function () {
          input.value = '';
          caja.textContent = '';
          alElegir(v);
        });
        caja.appendChild(b);
      });
    }
    input.addEventListener('input', pintar);
    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      var primero = caja.querySelector('button:not(:disabled)');
      if (primero) primero.click();
    });
  }

  function controlCantidad(valor, maximo, alCambiar, grande) {
    var caja = el('div', 'cant' + (grande ? ' grande' : ''));
    var menos = el('button', '', '−');
    menos.type = 'button';
    menos.setAttribute('aria-label', 'Quitar uno');
    var campo = el('input');
    campo.type = 'text';
    campo.inputMode = 'numeric';
    campo.value = valor;
    campo.setAttribute('aria-label', 'Cantidad');
    var mas = el('button', 'mas', '+');
    mas.type = 'button';
    mas.setAttribute('aria-label', 'Agregar uno');
    var poner = function (n) {
      n = Math.max(1, n);
      if (maximo !== null) n = Math.min(maximo, n);
      alCambiar(n);
    };
    menos.addEventListener('click', function () { poner(num(campo.value) - 1); });
    mas.addEventListener('click', function () { poner(num(campo.value) + 1); });
    campo.addEventListener('change', function () { poner(num(campo.value)); });
    campo.addEventListener('focus', function () { campo.select(); });
    caja.appendChild(menos);
    caja.appendChild(campo);
    caja.appendChild(mas);
    return caja;
  }

  /* ---- Venta y salida de material: lista de productos ---- */
  var carrito = document.getElementById('carrito');
  if (carrito) {
    var esVenta = carrito.dataset.modo === 'venta';
    var editaPrecio = carrito.dataset.editaPrecio === '1';
    var lista = document.getElementById('items');
    var oculto = document.getElementById('items-json');
    var guardar = document.getElementById('guardar');
    var motivo = document.getElementById('motivo-bloqueo');
    var vendedor = document.getElementById('vendedor');
    var items = [];

    leer('items-iniciales', []).forEach(function (it) {
      var v = porId[it.id];
      if (!v) return;
      items.push({ v: v, cantidad: Math.max(1, num(it.cantidad)), precio: editaPrecio && it.precio != null ? num(it.precio) : v.p });
    });

    var pintar = function () {
      lista.textContent = '';
      var total = 0, bajoMinimo = false;
      if (!items.length) lista.appendChild(el('p', 'gris', 'Todavía no agregó ningún producto.'));
      items.forEach(function (it, i) {
        var v = it.v;
        var fila = el('div', esVenta ? 'item venta' : 'item');
        var nombre = el('div', 'nombre');
        nombre.appendChild(el('div', 'fuerte', v.n));
        nombre.appendChild(el('div', 'chico gris', v.c + ' · Stock: ' + v.s));
        var quitar = el('button', 'quitar', 'Quitar');
        quitar.type = 'button';
        quitar.addEventListener('click', function () { items.splice(i, 1); pintar(); });
        nombre.appendChild(quitar);
        fila.appendChild(nombre);

        var cant = el('div');
        cant.appendChild(controlCantidad(it.cantidad, v.s, function (n) { it.cantidad = n; pintar(); }));
        if (it.cantidad >= v.s) cant.appendChild(el('div', 'nota-precio centro fuerte', 'No hay más en stock'));
        fila.appendChild(cant);

        if (esVenta) {
          var precio = el('div');
          var linea = el('div', 'precio');
          linea.appendChild(el('span', 'gris', 'Gs.'));
          if (editaPrecio) {
            var campo = el('input');
            campo.type = 'text';
            campo.inputMode = 'numeric';
            campo.value = fmt(it.precio);
            campo.setAttribute('aria-label', 'Precio unitario con IVA');
            if (it.precio < v.mi) campo.className = 'mal';
            campo.addEventListener('change', function () { it.precio = num(campo.value); pintar(); });
            campo.addEventListener('focus', function () { campo.select(); });
            linea.appendChild(campo);
          } else {
            linea.appendChild(el('span', 'fuerte', fmt(it.precio)));
          }
          precio.appendChild(linea);
          if (it.precio < v.mi) {
            bajoMinimo = true;
            precio.appendChild(el('div', 'nota-precio abajo', 'No se puede vender por menos de ' + gs(v.mi)));
          } else if (it.precio > v.ma) {
            precio.appendChild(el('div', 'nota-precio arriba', 'Aviso: está por encima del máximo (' + gs(v.ma) + ')'));
          } else if (editaPrecio) {
            precio.appendChild(el('div', 'nota-precio', 'Mínimo ' + gs(v.mi) + ' · Máximo ' + gs(v.ma)));
          }
          fila.appendChild(precio);
          fila.appendChild(el('div', 'importe', gs(it.cantidad * it.precio)));
          total += it.cantidad * it.precio;
        }
        lista.appendChild(fila);
      });

      if (esVenta) {
        var sub = Math.floor((total * 10 + 5) / 11);
        document.getElementById('t-subtotal').textContent = gs(sub);
        document.getElementById('t-iva').textContent = gs(total - sub);
        document.getElementById('t-total').textContent = gs(total);
        var pct = 0;
        if (vendedor && vendedor.selectedOptions.length) pct = parseFloat(vendedor.selectedOptions[0].dataset.pct || '0');
        var com = document.getElementById('t-comision');
        if (com) com.textContent = gs(total * pct / 100);
      }
      oculto.value = JSON.stringify(items.map(function (it) {
        return { id: it.v.id, cantidad: it.cantidad, precio: it.precio };
      }));
      guardar.disabled = !items.length || bajoMinimo;
      motivo.textContent = bajoMinimo ? 'Corrija el precio marcado para poder guardar.' : '';
    };

    buscador(document.getElementById('buscar'), document.getElementById('resultados'), true, function (v) {
      var ya = items.filter(function (it) { return it.v.id === v.id; })[0];
      if (ya) ya.cantidad = Math.min(v.s, ya.cantidad + 1);
      else items.push({ v: v, cantidad: 1, precio: v.p });
      pintar();
    });
    if (vendedor) vendedor.addEventListener('change', pintar);
    pintar();

    /* Forma de pago: el vencimiento solo aparece en crédito. */
    var vence = document.getElementById('caja-vence');
    var formas = document.querySelectorAll('input[name=forma_pago]');
    var verVence = function () {
      var credito = document.querySelector('input[name=forma_pago]:checked');
      if (vence) vence.hidden = !(credito && credito.value === 'credito');
    };
    formas.forEach(function (f) { f.addEventListener('change', verVence); });
    verVence();

    /* Salida de material: si se cobra aparte, se hace como venta. */
    var modos = document.querySelectorAll('input[name=modo]');
    var verModo = function () {
      var m = document.querySelector('input[name=modo]:checked');
      var aparte = m && m.value === 'aparte';
      document.getElementById('bloque-incluido').hidden = aparte;
      document.getElementById('bloque-aparte').hidden = !aparte;
      var cliente = document.getElementById('cliente');
      var ir = document.getElementById('ir-venta');
      ir.href = ir.dataset.base + (cliente.value ? '?cliente=' + cliente.value : '');
    };
    if (modos.length) {
      modos.forEach(function (m) { m.addEventListener('change', verModo); });
      document.getElementById('cliente').addEventListener('change', verModo);
      verModo();
    }

    /* Evita guardar dos veces por doble toque. */
    carrito.addEventListener('submit', function () { guardar.disabled = true; });
  }

  /* ---- Entrada de mercadería: un producto por vez ---- */
  var entrada = document.getElementById('entrada');
  if (entrada) {
    var elegido = null, cantidad = 1;
    var info = document.getElementById('producto-info');
    var cajaCant = document.getElementById('caja-cantidad');
    var queda = document.getElementById('queda');
    var idOculto = document.getElementById('variante');
    var cantOculta = document.getElementById('cantidad');
    var boton = document.getElementById('guardar');
    var pintarEntrada = function () {
      boton.disabled = !elegido;
      document.getElementById('bloque-cantidad').hidden = !elegido;
      if (!elegido) { info.textContent = 'Escriba el nombre o el código y toque el producto.'; return; }
      info.textContent = '';
      info.appendChild(el('div', 'fuerte', elegido.n));
      info.appendChild(el('div', 'gris', 'Código ' + elegido.c + (elegido.l ? ' · Lugar ' + elegido.l : '') + ' · Stock ahora: ' + elegido.s));
      idOculto.value = elegido.id;
      cantOculta.value = cantidad;
      cajaCant.textContent = '';
      cajaCant.appendChild(controlCantidad(cantidad, null, function (n) { cantidad = n; pintarEntrada(); }, true));
      queda.textContent = elegido.s + cantidad;
    };
    buscador(document.getElementById('buscar'), document.getElementById('resultados'), false, function (v) {
      elegido = v; cantidad = 1; pintarEntrada();
    });
    entrada.addEventListener('submit', function () { boton.disabled = true; });
    pintarEntrada();
  }

  /* Campos de dinero: muestra los puntos de miles al salir del campo. */
  document.querySelectorAll('input[data-gs]').forEach(function (campo) {
    campo.addEventListener('change', function () { campo.value = campo.value.trim() ? fmt(num(campo.value)) : ''; });
  });

  /* Acciones que piden confirmación antes de enviarse. */
  document.querySelectorAll('form[data-confirmar]').forEach(function (form) {
    form.addEventListener('submit', function (e) {
      if (!window.confirm(form.dataset.confirmar)) e.preventDefault();
    });
  });

  var imprimir = document.getElementById('imprimir');
  if (imprimir) imprimir.addEventListener('click', function () { window.print(); });
})();

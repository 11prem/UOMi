package expo.modules.uomipush

import android.os.Bundle
import android.os.Handler
import android.os.Looper

/**
 * The way the push service (which may run with no app screen at all) tells JavaScript what happened. While the app's
 * JavaScript is running, `listener` is set by the module and events are delivered on the main thread; while it is not,
 * events are dropped here, and nothing is lost: the notification was already shown natively, and the address was already
 * saved in UomiPushStore for the app to read when it opens.
 */
object UomiPushEvents {
  @Volatile
  var listener: ((Bundle) -> Unit)? = null

  private val main = Handler(Looper.getMainLooper())

  fun emit(event: Bundle) {
    val target = listener ?: return
    main.post { target(event) }
  }
}

package expo.modules.uomipush

import android.content.Context

/**
 * The last address the distributor gave UOMi. It is kept on the phone, not only in memory: the address can arrive while
 * the app is closed (the service runs on its own), and the app sends it to the server the next time it opens.
 */
object UomiPushStore {
  private const val FILE = "uomi_push"

  data class Registration(val endpoint: String, val pubKey: String, val auth: String)

  private fun prefs(context: Context) = context.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)

  fun save(context: Context, registration: Registration) {
    prefs(context).edit()
      .putString("endpoint", registration.endpoint)
      .putString("pubKey", registration.pubKey)
      .putString("auth", registration.auth)
      .apply()
  }

  fun load(context: Context): Registration? {
    val p = prefs(context)
    val endpoint = p.getString("endpoint", null) ?: return null
    val pubKey = p.getString("pubKey", null) ?: return null
    val auth = p.getString("auth", null) ?: return null
    return Registration(endpoint, pubKey, auth)
  }

  fun clear(context: Context) {
    prefs(context).edit().clear().apply()
  }
}

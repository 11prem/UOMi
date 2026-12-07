package expo.modules.uomipush

import android.os.Bundle
import android.util.Log
import org.json.JSONObject
import org.unifiedpush.android.connector.FailedReason
import org.unifiedpush.android.connector.PushService
import org.unifiedpush.android.connector.data.PushEndpoint
import org.unifiedpush.android.connector.data.PushMessage

/**
 * Receives what the distributor (ntfy and the like) sends, whether or not the app is running. The connector library
 * starts this service itself. It never needs the JavaScript side: it saves the address, shows the notification, and only
 * then tells JavaScript, if JavaScript happens to be running.
 */
class UomiPushService : PushService() {
  override fun onNewEndpoint(endpoint: PushEndpoint, instance: String) {
    val keys = endpoint.pubKeySet
    if (keys == null) {
      // Without the phone's keys the server cannot encrypt, and spec 3.x requires encrypted messages: this distributor
      // cannot be used with UOMi.
      Log.e(TAG, "The distributor gave an endpoint without keys; not registering it")
      emit("registrationFailed", "reason" to "NO_KEYS")
      return
    }
    UomiPushStore.save(applicationContext, UomiPushStore.Registration(endpoint.url, keys.pubKey, keys.auth))
    emit("registered", "provider" to "unifiedpush", "endpoint" to endpoint.url, "pubKey" to keys.pubKey, "auth" to keys.auth)
  }

  override fun onMessage(message: PushMessage, instance: String) {
    if (!message.decrypted) {
      Log.w(TAG, "A push could not be decrypted; ignoring it")
      return
    }
    try {
      val json = JSONObject(String(message.content, Charsets.UTF_8))
      NotificationRenderer.show(
        applicationContext,
        NotificationRenderer.Content(
          id = json.optLong("id", 0L).toInt(),
          title = json.optString("title").ifEmpty { null },
          body = json.optString("body").ifEmpty { null },
          url = json.optString("url").ifEmpty { null },
        ),
      )
    } catch (error: Exception) {
      Log.e(TAG, "Could not show a push: ${error.javaClass.simpleName}")
      emit("error", "message" to (error.message ?: error.javaClass.simpleName))
    }
    emit("message") // so an open app can refresh its lists
  }

  override fun onRegistrationFailed(reason: FailedReason, instance: String) {
    emit("registrationFailed", "reason" to reason.name)
  }

  override fun onUnregistered(instance: String) {
    UomiPushStore.clear(applicationContext)
    emit("unregistered")
  }

  private fun emit(type: String, vararg fields: Pair<String, String>) {
    val event = Bundle().apply {
      putString("type", type)
      fields.forEach { (key, value) -> putString(key, value) }
    }
    UomiPushEvents.emit(event)
  }

  private companion object {
    const val TAG = "UomiPushService"
  }
}

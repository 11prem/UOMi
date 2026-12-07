package expo.modules.uomipush

import android.content.Context
import expo.modules.kotlin.Promise
import expo.modules.kotlin.exception.CodedException
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import org.unifiedpush.android.connector.INSTANCE_DEFAULT
import org.unifiedpush.android.connector.UnifiedPush

/**
 * What the app's JavaScript can ask of the phone (src/services/notifications/nativePush.ts is the other half).
 * Android only: choose a distributor, register with it, and read the address it gives. The permission to show
 * notifications is asked from JavaScript (React Native's PermissionsAndroid), so it is not here.
 */
class UomiPushModule : Module() {
  private val context: Context
    get() = appContext.reactContext ?: throw CodedException("The app context is not ready yet")

  override fun definition() = ModuleDefinition {
    Name("UomiPush")
    Events("push")

    OnCreate {
      UomiPushEvents.listener = { event -> sendEvent("push", event) }
    }
    OnDestroy {
      UomiPushEvents.listener = null
    }

    // The UnifiedPush apps installed on the phone. Nothing here is a Google service: there is no built-in FCM distributor.
    Function("getDistributors") {
      val saved = UnifiedPush.getSavedDistributor(context)
      UnifiedPush.getDistributors(context).map { id ->
        mapOf("id" to id, "name" to labelOf(id), "isSaved" to (id == saved))
      }
    }

    Function("getSavedDistributor") {
      UnifiedPush.getSavedDistributor(context)
    }

    // Choosing another app means the old address is of no use: forget it, and the next register asks the new one.
    Function("saveDistributor") { id: String? ->
      if (id != null) UnifiedPush.saveDistributor(context, id) else UnifiedPush.removeDistributor(context)
      UomiPushStore.clear(context)
    }

    AsyncFunction("register") { vapidPublicKey: String?, promise: Promise ->
      when {
        UnifiedPush.getSavedDistributor(context) == null ->
          promise.reject(CodedException("Choose a UnifiedPush app before registering"))
        vapidPublicKey.isNullOrEmpty() ->
          promise.reject(CodedException("The server did not send a public key"))
        else -> {
          // The answer comes back to UomiPushService.onNewEndpoint, which saves it and tells JavaScript.
          UnifiedPush.register(context, INSTANCE_DEFAULT, "UOMi needs this to tell you about payments", vapidPublicKey)
          promise.resolve()
        }
      }
    }

    // The last address the distributor gave. It survives restarts, so one that arrived while the app was closed is not lost.
    Function("getRegistration") {
      UomiPushStore.load(context)?.let {
        mapOf("type" to "registered", "provider" to "unifiedpush", "endpoint" to it.endpoint, "pubKey" to it.pubKey, "auth" to it.auth)
      }
    }

    Function("unregister") {
      UnifiedPush.unregister(context, INSTANCE_DEFAULT)
      UomiPushStore.clear(context)
    }
  }

  private fun labelOf(packageName: String): String =
    try {
      val pm = context.packageManager
      pm.getApplicationLabel(pm.getApplicationInfo(packageName, 0)).toString()
    } catch (_: Exception) {
      packageName
    }
}
